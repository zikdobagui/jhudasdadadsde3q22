"""Licenças, isolamento e gerenciador: sem Telegram real e sem tokens reais."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import subprocess
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import botpai_servidor as servidor
from bot_pai import gerenciador, filho_bootstrap


class ServidorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cred = Path(self.tmp.name) / 'cred.json'
        cred.write_text(json.dumps({'api-bot': '111111111:' + 'a'*35,
                                    'botpai_runner_key': 'master-teste'}), encoding='utf-8')
        for name, value in [('DB_PATH', str(Path(self.tmp.name)/'botpai.db')),
                            ('CRED_PATH', str(cred)), ('_tentativas', {}), ('_codigos_dono', {}),
                            ('FOTOS_DIR', str(Path(self.tmp.name) / 'fotos'))]:
            p = patch.object(servidor, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.api = patch.object(servidor.requests, 'get', return_value=SimpleNamespace(
            status_code=200, json=lambda: {'ok': True, 'result': {'username': 'loja_teste_bot'}}))
        self.api.start()
        self.addCleanup(self.api.stop)
        self.aviso = patch.object(servidor, '_avisar')
        self.aviso.start()
        self.addCleanup(self.aviso.stop)
        self.runner = {'runner_key': 'master-teste', 'runner_id': 'runner-A-123456789'}

    def criar(self, owner=123456789, token_id=222222222, modo='proprio'):
        keys, _ = servidor.gerar_keys('1d')
        return servidor.resgatar({'key': keys[0], 'token': str(token_id)+':'+ 'b'*35,
            'dono_id': str(owner), 'nome_loja': 'Loja teste', 'estoque_modo': modo},
            'teste', 'https://site.test', usuario_id=owner)

    def auth(self, bot):
        return {'bot_id': bot['bot_id'], 'chave': bot['chave']}

    def sql(self, sql, params=()):
        con = servidor._con()
        try:
            con.execute(sql, params)
            con.commit()
        finally:
            con.close()

    def test_duracoes_e_key_uso_unico(self):
        self.assertEqual(servidor.parse_duracao('1m'), 30*86400)
        keys, _ = servidor.gerar_keys('1d')
        data = dict(key=keys[0], token='222222222:'+ 'b'*35, dono_id='123456789', nome_loja='Loja')
        bot = servidor.resgatar(data, 'teste', 'https://site.test', 123456789)
        self.assertRegex(bot['bot_id'], r'^BF-[A-F0-9]{8}$')
        with self.assertRaises(servidor.ErroBotPai):
            servidor.resgatar(data, 'teste', 'https://site.test', 123456789)
        publico = servidor.painel(self.auth(bot), 'teste')
        self.assertNotIn('token', publico)
        self.assertNotIn('segredo', publico)

    def test_dono_nao_pode_ser_de_outra_conta(self):
        keys, _ = servidor.gerar_keys('1d')
        bot = servidor.resgatar(dict(key=keys[0], token='222222222:'+'b'*35,
            dono_id='987654321', nome_loja='Loja', estoque_modo='central'), 'teste', 'https://site.test')
        self.assertFalse(servidor.painel(self.auth(bot), 'teste')['dono_verificado'])
        config = servidor.runner_sync(self.runner, 'https://site.test')['bots'][0]
        self.assertIsNone(servidor.dono_por_segredo(config['segredo']))
        with self.assertRaises(servidor.ErroBotPai):
            servidor.vincular_dono(self.auth(bot), 'teste', 123456789)
        servidor.vincular_dono(self.auth(bot), 'teste', 987654321)
        self.assertEqual(servidor.dono_por_segredo(config['segredo']), '987654321')

    def test_estado_online_exige_confirmacao_de_polling(self):
        bot = self.criar()
        self.assertEqual(servidor.painel(self.auth(bot), 'teste')['estado_processo'], 'aguardando_gerenciador')
        servidor.runner_sync(self.runner, 'https://site.test')
        def informar(estado):
            servidor.runner_sync({**self.runner, 'estados': {bot['bot_id']: estado}}, 'https://site.test')
            return servidor.painel(self.auth(bot), 'teste')
        estado = informar({'rodando': True})
        self.assertTrue(estado['processo_ativo'])
        self.assertFalse(estado['online'])
        self.assertTrue(informar({'rodando': True, 'pronto': True, 'fase': 'conectado'})['online'])
        estado = informar({'rodando': True, 'pronto': False, 'fase': 'falha_telegram', 'erro': True, 'codigo': '409'})
        self.assertFalse(estado['online'])
        self.assertIn('conflito', estado['erro'])

    def test_capacidade_limita_hospedagem_local(self):
        self.criar()
        self.criar(token_id=333333333)
        dados = servidor.runner_sync({**self.runner, 'capacidade': 1}, 'https://site.test')
        self.assertEqual(len(dados['bots']), 1)

    def test_adm_ativa_bot_da_fila_sem_derrubar_os_outros(self):
        local = {**self.runner, 'runner_id': 'local-A-1234567890', 'capacidade': 1, 'memoria_mb': 300}
        ligados = lambda: {b['id'] for b in servidor.runner_sync(local, 'https://site.test')['bots']}
        a, b, c = (self.criar(token_id=n)['bot_id'] for n in (222222222, 333333333, 444444444))
        with self.assertRaises(servidor.ErroBotPai):   # gerenciador ainda não apareceu
            servidor.ativar_bot(b)
        self.assertEqual(ligados(), {a})
        painel = servidor.painel_admin()
        self.assertEqual({x['id'] for x in painel['bots'] if x['na_fila']}, {b, c})
        self.assertEqual(painel['hospedagem'], {'ativa': True, 'vagas': 1, 'usadas': 1, 'memoria_mb': 300})
        servidor.ativar_bot(c)                         # o mais novo passa na frente de b
        self.assertEqual(ligados(), {a, c})
        self.assertEqual([x['id'] for x in servidor.painel_admin()['bots'] if x['na_fila']], [b])
        servidor.desligar_bot(c)                       # a vaga extra fecha: b continua esperando
        self.assertEqual(ligados(), {a})
        servidor.desligar_bot(a)                       # a vaga padrão fica livre para o próximo
        self.assertEqual(ligados(), {b})
        with self.assertRaises(servidor.ErroBotPai):
            servidor.ativar_bot('BF-00000000')

    def test_vaga_extra_nao_vale_para_gerenciador_externo(self):
        self.criar()
        self.criar(token_id=333333333)
        con = servidor._con()
        servidor._salvar_ajuste(con, 'vagas', 5)
        con.commit()
        con.close()
        self.assertEqual(len(servidor.runner_sync({**self.runner, 'capacidade': 1}, 'https://site.test')['bots']), 1)

    def test_trocar_dono_desfaz_vinculo_e_pagamentos_nao_vazam(self):
        bot = self.criar()
        servidor.vincular_dono(self.auth(bot), 'teste', 123456789)
        info = servidor.editar({**self.auth(bot), 'dono_id': '987654321'}, 'teste')
        self.assertEqual(info['dono_id'], '987654321')
        self.assertFalse(info['dono_verificado'])
        servidor.editar({**self.auth(bot), 'config': {'token_mp': 'segredo-pagamento'}}, 'teste')
        publico = servidor.painel(self.auth(bot), 'teste')
        self.assertNotIn('segredo-pagamento', json.dumps(publico))
        self.assertTrue(publico['credenciais_configuradas']['token_mp'])
        self.assertTrue(next(g for g in publico['gateways'] if g['id'] == 'mercado_pago')['configurado'])

    def test_vincular_dono_por_codigo_no_telegram(self):
        bot = self.criar()
        enviados = []
        with patch.object(servidor, '_enviar_telegram',
                          side_effect=lambda token, chat, texto: enviados.append(texto) or True):
            servidor.vincular_codigo(self.auth(bot), 'teste')
        codigo = enviados[0].split('<code>')[1].split('</code>')[0]
        with self.assertRaises(servidor.ErroBotPai):
            servidor.vincular_confirmar({**self.auth(bot), 'codigo': '000000' if codigo != '000000' else '111111'}, 'teste')
        info = servidor.vincular_confirmar({**self.auth(bot), 'codigo': codigo}, 'teste')
        self.assertTrue(info['dono_verificado'])

    def test_config_admins_canais_e_gateways(self):
        bot = self.criar()
        info = servidor.editar({**self.auth(bot), 'config': {
            'admins': '111111111\n222222222, 111111111', 'canal_log': '-1001234567890', 'canal_vendas': '',
            'gateways': {'misticpay': {'client_id': 'cid-secreto', 'client_secret': 'cs-secreto'}},
            'gateway_ativo': 'misticpay', 'pix_automatico': True, 'pix_manual': True, 'min_pix': '5'}}, 'teste')
        self.assertEqual(info['config']['admins'], ['111111111', '222222222'])
        self.assertEqual(info['config']['canal_log'], '-1001234567890')
        self.assertNotIn('cs-secreto', json.dumps(info))
        self.assertTrue(next(g for g in info['gateways'] if g['id'] == 'misticpay')['ativo'])
        with self.assertRaises(servidor.ErroBotPai):
            servidor.editar({**self.auth(bot), 'config': {'gateway_ativo': 'nexget'}}, 'teste')
        with self.assertRaises(servidor.ErroBotPai):
            servidor.editar({**self.auth(bot), 'config': {'canal_log': '@meucanal'}}, 'teste')
        info = servidor.editar({**self.auth(bot), 'config': {'gateways': {'misticpay': {'remover': True}}}}, 'teste')
        self.assertFalse(info['config']['pix_automatico'])

    def test_gateway_legado_preserva_selecao_e_remocao(self):
        bot = self.criar()
        self.sql('UPDATE bots SET config_json=? WHERE id=?',
                 (json.dumps({'pushinpay_token': 'token-antigo'}), bot['bot_id']))
        info = servidor.editar({**self.auth(bot), 'config': {'pix_automatico': True}}, 'teste')
        self.assertEqual(info['config']['gateway_ativo'], 'pushinpay')
        info = servidor.editar({**self.auth(bot), 'config': {
            'gateways': {'pushinpay': {'remover': True}}}}, 'teste')
        self.assertFalse(info['config']['pix_automatico'])
        self.assertFalse(any(g['configurado'] or g['ativo'] for g in info['gateways']))

    def test_troca_de_dono_invalida_codigo_mesmo_ao_voltar(self):
        bot = self.criar()
        with patch.object(servidor, '_enviar_telegram', return_value=True):
            servidor.vincular_codigo(self.auth(bot), 'teste')
        self.assertIn(bot['bot_id'], servidor._codigos_dono)
        servidor.editar({**self.auth(bot), 'dono_id': '987654321'}, 'teste')
        servidor.editar({**self.auth(bot), 'dono_id': '123456789'}, 'teste')
        self.assertNotIn(bot['bot_id'], servidor._codigos_dono)

    def test_pagador_valida_cpf_e_nao_volta_completo(self):
        bot = self.criar()
        with self.assertRaises(servidor.ErroBotPai):
            servidor.editar({**self.auth(bot), 'config': {'pagador_nome': 'Fulana Teste',
                                                          'pagador_cpf': '12345678900'}}, 'teste')
        info = servidor.editar({**self.auth(bot), 'config': {'pagador_nome': 'Fulana Teste',
                                                             'pagador_cpf': '529.982.247-25'}}, 'teste')
        self.assertEqual(info['pagador']['nome'], 'Fulana Teste')
        self.assertNotIn('52998224725', json.dumps(info))
        info = servidor.editar({**self.auth(bot), 'config': {'pix_manual': True}}, 'teste')
        self.assertEqual(info['pagador']['nome'], 'Fulana Teste')  # salvar outra coisa mantém
        info = servidor.editar({**self.auth(bot), 'config': {'pagador_remover': True}}, 'teste')
        self.assertIsNone(info['pagador'])

    def test_pagador_padrao_vai_para_filhos_da_equipe_e_nao_para_externos(self):
        bot = self.criar()
        servidor.salvar_pagador_padrao('Fulana Teste', '52998224725')
        con = servidor._con()
        row = con.execute('SELECT * FROM bots WHERE id=?', (bot['bot_id'],)).fetchone()
        con.close()
        self.assertEqual(servidor._config_filho(row)['config']['pagador']['cpf'], '52998224725')
        info = servidor.painel(self.auth(bot), 'teste')
        self.assertTrue(info['pagador_padrao'])
        self.assertNotIn('52998224725', json.dumps(info))
        servidor.editar({**self.auth(bot), 'hospedagem': 'externa'}, 'teste')
        con = servidor._con()
        row = con.execute('SELECT * FROM bots WHERE id=?', (bot['bot_id'],)).fetchone()
        con.close()
        self.assertNotIn('pagador', servidor._config_filho(row)['config'])
        servidor.salvar_pagador_padrao(None, None)
        self.assertIsNone(servidor._pagador_padrao())

    def test_entrada_obrigatoria_valida_destinos(self):
        bot = self.criar()
        def salvar(**campos):
            return servidor.editar({**self.auth(bot), 'config': campos}, 'teste')['config']
        with self.assertRaises(servidor.ErroBotPai):  # canal de referências ainda não salvo
            salvar(entrada_obrigatoria=True, entrada_destino='referencia', entrada_link='@meucanal')
        with self.assertRaises(servidor.ErroBotPai):  # convite privado sem ID
            salvar(entrada_obrigatoria=True, entrada_destino='outro', entrada_link='https://t.me/+abcdefgh123')
        with self.assertRaises(servidor.ErroBotPai):  # não é link do Telegram
            salvar(entrada_obrigatoria=True, entrada_destino='outro', entrada_link='https://exemplo.com/x')
        with self.assertRaises(servidor.ErroBotPai):  # bot reserva precisa ser um bot
            salvar(entrada_obrigatoria=True, entrada_destino='nenhum', entrada_bot='@meucanal')
        cfg = salvar(entrada_obrigatoria=True, entrada_destino='outro', entrada_link='@meucanal')
        self.assertEqual(cfg['entrada_link'], 'https://t.me/meucanal')
        servidor.editar({**self.auth(bot), 'config': {'canal_vendas': '-1001234567890'}}, 'teste')
        cfg = salvar(entrada_obrigatoria=True, entrada_destino='referencia', entrada_link='https://t.me/+abcdefgh123',
                     entrada_bot='@loja_reserva_bot')
        self.assertTrue(cfg['entrada_obrigatoria'])
        self.assertEqual(cfg['entrada_bot'], 'https://t.me/loja_reserva_bot')
        self.assertFalse(salvar(entrada_obrigatoria=False)['entrada_obrigatoria'])

    def test_pagador_pelo_comando_do_filho(self):
        bot = self.criar()
        servidor.editar({**self.auth(bot), 'config': {'admins': '555555555'}}, 'teste')
        lic = next(b for b in servidor.runner_sync(self.runner, 'https://site.test')['bots']
                   if b['id'] == bot['bot_id'])
        base = {'bot_id': bot['bot_id'], 'segredo': lic['segredo'], 'runner_id': self.runner['runner_id']}
        with self.assertRaises(servidor.ErroBotPai):  # sem a licença certa
            servidor.pagador_filho({**base, 'segredo': 'errado', 'usuario_id': 123456789,
                                    'nome': 'Fulana Teste', 'cpf': '52998224725'})
        with self.assertRaises(servidor.ErroBotPai):  # cliente comum não pode
            servidor.pagador_filho({**base, 'usuario_id': 999999999, 'nome': 'Fulana Teste', 'cpf': '52998224725'})
        with self.assertRaises(servidor.ErroBotPai):  # CPF inválido
            servidor.pagador_filho({**base, 'usuario_id': 123456789, 'nome': 'Fulana Teste', 'cpf': '12345678900'})
        servidor.pagador_filho({**base, 'usuario_id': 555555555, 'nome': 'Fulana Teste', 'cpf': '52998224725'})
        self.assertEqual(servidor.painel(self.auth(bot), 'teste')['pagador']['nome'], 'Fulana Teste')
        servidor.pagador_filho({**base, 'usuario_id': 123456789, 'remover': True})
        self.assertIsNone(servidor.painel(self.auth(bot), 'teste')['pagador'])

    def test_foto_do_bot_cai_para_a_do_dono(self):
        from PIL import Image
        bot = self.criar()
        alvos = []
        def baixar(token, alvo):
            alvos.append(str(alvo))
            return None if len(alvos) == 1 else Image.new('RGB', (256, 256), 'blue')
        with patch.object(servidor, '_baixar_foto', side_effect=baixar), \
                patch.object(servidor.threading, 'Thread', side_effect=lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args))):
            url = servidor.painel(self.auth(bot), 'teste')['foto_url']
            servidor.painel(self.auth(bot), 'teste')  # foto recente: não baixa de novo
        self.assertEqual(alvos, ['222222222', '123456789'])  # primeiro o bot, depois o dono
        self.assertRegex(url, r'^/avatar/[a-f0-9]{24}\.jpg\?v=\d+$')
        self.assertNotIn(bot['bot_id'], url)

    def test_boas_vindas_no_canal_de_referencias(self):
        bot = self.criar()
        def salvar(**campos):
            return servidor.editar({**self.auth(bot), 'config': campos}, 'teste')['config']
        with self.assertRaises(servidor.ErroBotPai):  # sem canal de referências
            salvar(boas_vindas_ativo=True)
        with self.assertRaises(servidor.ErroBotPai):  # linha de emoji inválida
            salvar(boas_vindas_emojis='🎉 = abc')
        salvar(canal_vendas='-1001234567890')
        cfg = salvar(boas_vindas_ativo=True, boas_vindas_texto='🎉 <b>Oi {nome}</b><script>x</script>',
                     boas_vindas_emojis='🎉 = 5368324170671202286\n\n🔥: 5420315771991497307', boas_vindas_foto=False)
        self.assertTrue(cfg['boas_vindas_ativo'])
        self.assertNotIn('<script>', cfg['boas_vindas_texto'])
        self.assertEqual(cfg['boas_vindas_emojis'], {'🎉': '5368324170671202286', '🔥': '5420315771991497307'})
        self.assertFalse(cfg['boas_vindas_foto'])

    def test_emojis_premium_mandados_ao_bot_filho(self):
        bot = self.criar()
        lic = next(b for b in servidor.runner_sync(self.runner, 'https://site.test')['bots'] if b['id'] == bot['bot_id'])
        base = {'bot_id': bot['bot_id'], 'segredo': lic['segredo'], 'runner_id': self.runner['runner_id']}
        with self.assertRaises(servidor.ErroBotPai):  # cliente comum
            servidor.emojis_filho({**base, 'usuario_id': 999999999, 'emojis': {'🎉': '5368324170671202286'}})
        servidor.emojis_filho({**base, 'usuario_id': 123456789, 'emojis': {'🎉': '5368324170671202286'}})
        r = servidor.emojis_filho({**base, 'usuario_id': 123456789, 'emojis': {'🔥': '5420315771991497307'}})
        self.assertEqual(r['total'], 2)
        cfg = servidor.painel(self.auth(bot), 'teste')['config']
        self.assertEqual(cfg['boas_vindas_emojis'], {'🎉': '5368324170671202286', '🔥': '5420315771991497307'})
        self.assertFalse(cfg['boas_vindas_ativo'])

    def test_revenda_lista_apenas_licencas_do_proprio_dono(self):
        import revenda
        base = Path(self.tmp.name)
        (base/'database').mkdir()
        with patch.object(servidor, 'DB_PATH', str(base/'database/botpai.db')), \
             patch.object(revenda, 'BASE', base):
            bot = self.criar()
            self.criar(owner=987654321, token_id=333333333)
            lista = revenda._bots(123456789)
        self.assertEqual([b['id'] for b in lista], [bot['bot_id']])
        self.assertNotIn('token', lista[0])
        self.assertNotIn('segredo', lista[0])

    def test_key_nao_e_consumida_com_token_invalido(self):
        keys, _ = servidor.gerar_keys('1d')
        with self.assertRaises(servidor.ErroBotPai):
            servidor.resgatar(dict(key=keys[0], token='invalido', dono_id='123456789',
                                  nome_loja='Loja'), 'teste', 'https://site.test', 123456789)
        self.assertIsNone(servidor.listar_keys()[0]['usada_em'])

    def test_token_principal_e_rotacao_do_mesmo_bot_rejeitados(self):
        self.criar()
        con = servidor._con()
        try:
            for token in ('111111111:'+ 'z'*35, '222222222:'+ 'z'*35):
                with self.assertRaises(servidor.ErroBotPai):
                    servidor._validar_token(token, con)
        finally:
            con.close()

    def test_renovacao_preserva_id_e_estende_tempo(self):
        bot = self.criar()
        antes = servidor.painel(self.auth(bot), 'teste')['expira_em']
        keys, _ = servidor.gerar_keys('1m')
        depois = servidor.renovar({**self.auth(bot), 'key': keys[0]}, 'teste')
        self.assertEqual(depois['id'], bot['bot_id'])
        self.assertAlmostEqual(depois['expira_em']-antes, 30*86400)

    def test_licenca_requer_runner_e_para_quando_desligado(self):
        bot = self.criar(modo='central')
        config = servidor.runner_sync(self.runner, 'https://site.test')['bots'][0]
        auth = {'bot_id': config['id'], 'segredo': config['segredo'], 'runner_id': self.runner['runner_id']}
        self.assertTrue(servidor.licenca(auth)['valido'])
        self.assertFalse(servidor.licenca({**auth, 'runner_id': 'outro'})['valido'])
        self.assertEqual(servidor.dono_por_segredo(config['segredo']), '123456789')
        servidor.acao({**self.auth(bot), 'acao': 'desligar'}, 'teste')
        self.assertFalse(servidor.licenca(auth)['valido'])
        self.assertIsNone(servidor.dono_por_segredo(config['segredo']))

    def test_dois_runners_nao_ligam_o_mesmo_bot(self):
        bot = self.criar()
        self.assertEqual(len(servidor.runner_sync(self.runner, 'https://site.test')['bots']), 1)
        outro = {**self.runner, 'runner_id': 'runner-B-123456789'}
        self.assertEqual(servidor.runner_sync(outro, 'https://site.test')['bots'], [])
        self.sql('UPDATE bots SET lease_ate=0 WHERE id=?', (bot['bot_id'],))
        self.assertEqual(len(servidor.runner_sync(outro, 'https://site.test')['bots']), 1)

    def test_instancia_individual_remove_apenas_apos_retencao(self):
        bot = self.criar()
        servidor.editar({**self.auth(bot), 'hospedagem': 'externa'}, 'teste')
        auth = {**self.auth(bot), 'runner_id': self.runner['runner_id']}
        servidor.instancia(auth, 'teste', 'https://site.test')
        self.sql('UPDATE bots SET expira_em=? WHERE id=?', (time.time()-31*86400, bot['bot_id']))
        resposta = servidor.instancia(auth, 'teste', 'https://site.test')
        self.assertEqual(resposta['apagar'], [bot['bot_id']])
        self.assertEqual(servidor.instancia({**auth, 'apagados': [bot['bot_id']]},
                                          'teste', 'https://site.test')['apagar'], [])

    def test_comandos_admin_e_runner_key_somente_dono(self):
        handlers = {}
        bot = Mock()
        def registrar(**kwargs):
            def decorator(fn):
                handlers[kwargs['commands'][0]] = (fn, kwargs['func'])
                return fn
            return decorator
        bot.message_handler.side_effect = registrar
        bot.callback_query_handler.side_effect = lambda **k: lambda fn: fn
        servidor.instalar_comandos(bot, lambda uid: uid in (1, 2), lambda uid: uid == 1,
                                   lambda: 'https://site.test')
        fn, filtro = handlers['botpai']
        msg = SimpleNamespace(chat=SimpleNamespace(type='private'), from_user=SimpleNamespace(id=3))
        self.assertFalse(filtro(msg))
        msg.from_user.id = 2
        self.assertTrue(filtro(msg))
        fn(msg)
        self.assertNotIn('master-teste', bot.reply_to.call_args.args[1])
        msg.from_user.id = 1
        fn(msg)
        self.assertIn('master-teste', bot.reply_to.call_args.args[1])

    def test_keys_web_geracao_listagem_e_cancelamento(self):
        import admin_painel
        user = SimpleNamespace(id=123456789, nome='Admin')
        def api(acao, body):
            with patch.object(admin_painel, '_registrar'):
                return admin_painel.tratar({}, {}, 10**13, '/api/admin/botpai/'+acao, body, user)
        r = api('gerar', {'duracao': '1m', 'quantidade': '2'})
        self.assertEqual(len(r['keys']), 2)
        self.assertEqual(r['duracao_texto'], '30 dias')
        self.assertEqual(len(api('listar', {})['keys']), 2)
        api('revogar', {'key': r['keys'][0]})
        with self.assertRaises(admin_painel.ErroAdmin):
            api('revogar', {'key': r['keys'][0]})
        with self.assertRaises(admin_painel.ErroAdmin):
            api('gerar', {'duracao': '1d', 'quantidade': 1.5})

    def test_keys_web_exige_admin_no_handler_http(self):
        from io import BytesIO
        import webapp
        h = object.__new__(webapp._H)
        h.path = '/api/admin/botpai/gerar'
        h.headers = {'Content-Length': '2'}
        h.rfile = BytesIO(b'{}')
        h.client_address = ('127.0.0.1', 0)
        h._resp = Mock()
        with patch('whatsapp_api.handle', return_value=False), \
             patch.object(webapp, '_auth', return_value=SimpleNamespace(id=123)), \
             patch('admin_painel.eh_admin', return_value=False), \
             patch.object(servidor, 'gerar_keys') as gerar:
            h.do_POST()
        self.assertEqual(h._resp.call_args.args[0], 403)
        gerar.assert_not_called()

    def test_cadastro_ignora_sessao_expirada_mas_vinculo_exige_login(self):
        from io import BytesIO
        import webapp
        body = json.dumps({'sessao': 'expirada'}).encode()
        h = object.__new__(webapp._H)
        h.headers = {'Content-Length': str(len(body))}
        h.client_address = ('127.0.0.1', 0)
        h._resp = Mock()
        with patch('whatsapp_api.handle', return_value=False), \
             patch.object(webapp, '_auth', side_effect=webapp.Erro('Sessão expirada.', 401)), \
             patch.object(servidor, 'tratar', return_value={'ok': True}) as tratar:
            h.path = '/api/botpai/resgatar'
            h.rfile = BytesIO(body)
            h.do_POST()
            self.assertEqual(h._resp.call_args.args[0], 200)
            self.assertIsNone(tratar.call_args.args[-1])
            tratar.reset_mock()
            h.path = '/api/botpai/vincular-dono'
            h.rfile = BytesIO(body)
            h.do_POST()
            self.assertEqual(h._resp.call_args.args[0], 401)
            tratar.assert_not_called()

    def test_botao_telegram_gera_key_somente_para_admin(self):
        callbacks = []
        bot = Mock()
        bot.message_handler.side_effect = lambda **k: lambda fn: fn
        def registrar(**kwargs):
            def decorador(fn):
                callbacks.append((kwargs['func'], fn))
                return fn
            return decorador
        bot.callback_query_handler.side_effect = registrar
        servidor.instalar_comandos(bot, lambda uid: uid == 1, lambda uid: uid == 1,
                                   lambda: 'https://site.test')
        call = SimpleNamespace(data='bpkey:1d', id='callback', from_user=SimpleNamespace(id=2),
                               message=SimpleNamespace(chat=SimpleNamespace(id=2, type='private')))
        handler = next(fn for pred, fn in callbacks if pred(call))
        handler(call)
        self.assertEqual(len(servidor.listar_keys()), 0)
        call.from_user.id = 1
        handler(call)
        self.assertEqual(servidor.listar_keys()[0]['duracao_seg'], 86400)

    def test_runner_individual_recebe_somente_seu_bot(self):
        bot = self.criar()
        servidor.editar({**self.auth(bot), 'hospedagem': 'externa'}, 'teste')
        self.criar(owner=987654321, token_id=333333333)
        r = servidor.instancia({**self.auth(bot), 'runner_id': self.runner['runner_id']}, 'teste', 'https://site.test')
        self.assertEqual([b['id'] for b in r['bots']], [bot['bot_id']])
        self.assertNotIn(bot['bot_id'], [b['id'] for b in servidor.runner_sync(self.runner, 'https://site.test')['bots']])
        with self.assertRaises(servidor.ErroBotPai):
            servidor.runner_sync({'runner_key': bot['chave'], 'runner_id': self.runner['runner_id']}, 'https://site.test')

    def test_expiracao_e_retencao_nao_apagam_bots_ativos(self):
        bot = self.criar()
        servidor.runner_sync(self.runner, 'https://site.test')
        r = servidor.runner_sync({**self.runner, 'apagados': [bot['bot_id']]}, 'https://site.test')
        self.assertEqual(r['apagar'], [])
        self.sql('UPDATE bots SET expira_em=? WHERE id=?', (time.time()-86400, bot['bot_id']))
        r = servidor.runner_sync(self.runner, 'https://site.test')
        self.assertEqual(r['bots'], [])
        self.assertEqual(r['apagar'], [])
        self.sql('UPDATE bots SET expira_em=? WHERE id=?', (time.time()-31*86400, bot['bot_id']))
        r = servidor.runner_sync(self.runner, 'https://site.test')
        self.assertEqual(r['apagar'], [bot['bot_id']])
        keys, _ = servidor.gerar_keys('1d')
        with self.assertRaises(servidor.ErroBotPai):
            servidor.renovar({**self.auth(bot), 'key': keys[0]}, 'teste')

    def test_resgate_concorrente_consumido_uma_vez(self):
        keys, _ = servidor.gerar_keys('1d')
        def resgatar(i):
            try:
                servidor.resgatar(dict(key=keys[0], token=str(400000000+i)+':'+'c'*35,
                    dono_id='123456789', nome_loja='Loja'), 'concorrente', 'https://site.test', 123456789)
                return True
            except servidor.ErroBotPai:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(resgatar, (1, 2))), 1)

    def test_api_http_login_runner_e_desligamento(self):
        import requests
        import webapp
        from http.server import ThreadingHTTPServer
        def auth(init, sessao):
            if sessao != 'sessao-teste':
                raise webapp.Erro('Faça login.', 401)
            return SimpleNamespace(id=123456789)
        server = ThreadingHTTPServer(('127.0.0.1', 0), webapp._H)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f'http://127.0.0.1:{server.server_port}'
        root = Path(self.tmp.name)/'runtimes'
        try:
            with patch('whatsapp_api.handle', return_value=False), \
                 patch.object(webapp, '_auth', side_effect=auth), \
                 patch.object(webapp, 'url_publica', return_value=url), \
                 patch.object(gerenciador, 'RUNTIME', root):
                keys, _ = servidor.gerar_keys('1d')
                body = dict(key=keys[0], token='222222222:'+ 'b'*35, dono_id='123456789',
                            nome_loja='Loja web', estoque_modo='proprio')
                response = requests.post(url+'/api/botpai/resgatar', json=body, timeout=10)
                self.assertEqual(response.status_code, 200, response.text)
                bot = response.json()
                proc = Mock()
                proc.poll.return_value = None
                manager = gerenciador.Gerenciador(dict(api_url=url, **self.runner))
                try:
                    with patch.object(gerenciador.subprocess, 'Popen', return_value=proc) as launch:
                        manager.ciclo()
                        self.assertEqual(launch.call_count, 1)
                        self.assertIn(bot['bot_id'], manager.processos)
                        servidor.acao({**self.auth(bot), 'acao': 'desligar'}, 'teste')
                        manager.ciclo()
                        proc.terminate.assert_called_once()
                        self.assertNotIn(bot['bot_id'], manager.processos)
                finally:
                    manager.encerrar()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


class GerenciadorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch = patch.object(gerenciador, 'RUNTIME', Path(self.tmp.name)/'runtime')
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.bot = {'id': 'BF-AABBCCDD', 'token': '222222222:'+ 'b'*35, 'username': 'loja_teste_bot',
                    'dono_id': '123456789', 'nome_loja': 'Minha loja', 'estoque_modo': 'proprio',
                    'segredo': 'segredo-filho', 'versao': 1, 'config': {}}

    def test_configuracoes_do_painel_chegam_ao_runtime(self):
        config = {'admins': ['222222222'], 'canal_log': '-1001234567890',
                  'canal_vendas': '-1009876543210', 'gateway_ativo': 'nexget',
                  'gateways': {'nexget': {'authorization': 'auth-teste', 'api_secret': 'secret-teste'}},
                  'pix_automatico': True, 'pix_manual': True, 'min_pix': 5,
                  'max_pix': 100, 'expiracao_pix': 15, 'bonus_pix': 10, 'bonus_pix_min': 20}
        path = gerenciador.preparar({**self.bot, 'config': config}, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['gateway_pagamento']['selecionada'], 'nexget')
        self.assertEqual(cred['gateway_pagamento']['nexget'], config['gateways']['nexget'])
        self.assertEqual(cred['status_pix_auto'], 'on')
        self.assertEqual(cred['status_pix_manu'], 'on')
        self.assertEqual(cred['destino_log'], config['canal_log'])
        self.assertEqual(cred['botpai_canal_vendas'], config['canal_vendas'])
        self.assertEqual(cred['min_pix'], 5)
        self.assertEqual(json.loads((path/'database/admins.json').read_text()),
                         {'admins': [{'id': 222222222}]})

    def test_entrada_obrigatoria_chega_ao_runtime(self):
        config = {'canal_vendas': '-1009876543210', 'entrada_obrigatoria': True, 'entrada_destino': 'referencia',
                  'entrada_link': 'https://t.me/+convite12345', 'entrada_bot': 'https://t.me/reserva_bot'}
        path = gerenciador.preparar({**self.bot, 'config': config}, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['bot_reserva_verificacao'], 'on')
        self.assertEqual(cred['grupo_reserva_id'], -1009876543210)
        self.assertEqual(cred['grupo_reserva_url'], 'https://t.me/+convite12345')
        self.assertEqual(cred['bot_reserva_url'], 'https://t.me/reserva_bot')
        config = {'entrada_obrigatoria': False, 'entrada_destino': 'nenhum', 'entrada_bot': 'https://t.me/reserva_bot'}
        path = gerenciador.preparar({**self.bot, 'config': config}, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['bot_reserva_verificacao'], 'off')
        self.assertEqual(cred['grupo_reserva_url'], '')

    def test_boas_vindas_chega_ao_runtime(self):
        config = {'canal_vendas': '-1009876543210', 'boas_vindas_ativo': True, 'boas_vindas_texto': 'Oi {nome}',
                  'boas_vindas_emojis': {'🎉': '5368324170671202286'}}
        path = gerenciador.preparar({**self.bot, 'config': config}, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['boas_vindas'], {'ativo': True, 'canal': '-1009876543210', 'texto': 'Oi {nome}',
                                               'foto': True, 'emojis': {'🎉': '5368324170671202286'}})
        self.assertTrue((path/'boas_vindas.py').exists())  # módulo copiado para o filho

    def test_pagador_fixo_chega_ao_runtime(self):
        config = {'pagador': {'nome': 'Fulana Teste', 'cpf': '52998224725'}}
        path = gerenciador.preparar({**self.bot, 'config': config}, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['pagador_fixo'], config['pagador'])
        path = gerenciador.preparar({**self.bot, 'config': {}}, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertNotIn('pagador_fixo', cred)

    def test_gateway_salva_no_filho_sobrevive_ao_reinicio(self):
        def preparar(config):
            path = gerenciador.preparar({**self.bot, 'config': config}, 'https://site.test', 'runner-A-123456789')
            arquivo = path/'settings/credenciais.json'
            return arquivo, json.loads(arquivo.read_text(encoding='utf-8'))
        nexget = {'authorization': 'token', 'api_secret': 'segredo'}
        arquivo, cred = preparar({})
        cred['gateway_pagamento'].update(nexget=nexget, selecionada='nexget')
        cred['status_pix_auto'] = 'on'
        arquivo.write_text(json.dumps(cred), encoding='utf-8')
        # Salvar qualquer coisa no painel sem gateway grava pix_automatico=False e gateway_ativo=''.
        _, cred = preparar({'gateways': {}, 'gateway_ativo': '', 'pix_automatico': False})
        self.assertEqual(cred['gateway_pagamento'], {'nexget': nexget, 'selecionada': 'nexget'})
        self.assertEqual(cred['status_pix_auto'], 'on')
        # O painel continua mandando quando tem gateway, e remover lá remove aqui.
        _, cred = preparar({'gateways': {'nexget': {**nexget, 'api_secret': 'novo'}}, 'gateway_ativo': 'nexget'})
        self.assertEqual(cred['gateway_pagamento']['nexget']['api_secret'], 'novo')
        _, cred = preparar({'gateways': {}, 'gateway_ativo': '', 'pix_automatico': False})
        self.assertNotIn('nexget', cred['gateway_pagamento'])
        self.assertEqual(cred['status_pix_auto'], 'off')

    def test_pessoas_do_bot_pai_chega_ao_filho_existente(self):
        path = gerenciador.preparar(self.bot, 'https://site.test', 'runner-A-123456789')
        (path/'pessoas.json').write_text('{"pessoa": []}', encoding='utf-8')
        gerenciador.preparar(self.bot, 'https://site.test', 'runner-A-123456789')
        self.assertEqual((path/'pessoas.json').read_bytes(), (gerenciador.SOURCE/'pessoas.json').read_bytes())

    def test_runtime_limpo_e_preserva_clientes_ao_reiniciar(self):
        path = gerenciador.preparar(self.bot, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['api-bot'], self.bot['token'])
        self.assertEqual(cred['id_dono'], 123456789)
        self.assertEqual(cred['token_mp'], '')
        self.assertEqual(cred['central_stock_api_key'], '')
        self.assertFalse((path/'image.jpg').exists())
        self.assertTrue((path/'webapp_static'/'index.html').is_file())   # loja web do filho
        self.assertFalse((path/'webapp_static'/'admin.html').exists())
        self.assertEqual(json.loads((path/'database/acessos.json').read_text()), {'acessos': []})
        self.assertEqual(list((path/'database/users').glob('*')), [])
        (path/'database/users/1.json').write_text('{"saldo": 10}')
        gerenciador.preparar({**self.bot, 'versao': 2}, 'https://site.test', 'runner-A-123456789')
        self.assertEqual(json.loads((path/'database/users/1.json').read_text())['saldo'], 10)

    def test_path_e_api_externa_inseguros_rejeitados(self):
        for id in ('../outro', 'BF-AABBCCDD/../outro', 'C:\\Windows'):
            with self.assertRaises(ValueError):
                gerenciador.caminho_bot(id)
        with self.assertRaises(ValueError):
            gerenciador.validar_url('http://site.test')
        self.assertEqual(gerenciador.validar_url('http://127.0.0.1:8765'), 'http://127.0.0.1:8765')

    def test_configuracao_local_nao_exige_gerenciador_json(self):
        source = Path(self.tmp.name)/'source'
        (source/'settings').mkdir(parents=True)
        (source/'settings/botpai.json').write_text('{"max_filhos":1}')
        (source/'settings/webapp.json').write_text('{"porta":8010}')
        with patch.object(gerenciador, 'SOURCE', source), \
             patch.dict(gerenciador.os.environ, {'PORT': ''}), \
             patch.object(servidor, 'runner_key', return_value='mestre-teste'):
            config = gerenciador.configuracao_local()
        self.assertEqual(config['api_url'], 'http://127.0.0.1:8010')
        self.assertEqual(config['capacidade'], 1)
        self.assertIn('runner_id', config)

    def test_start_inicia_gerenciador_local_automaticamente(self):
        import start
        processo = Mock()
        processo.poll.return_value = None
        with patch.object(start, 'auto_update'), patch.object(start, 'credenciais_disponiveis', return_value=True), \
             patch.object(start, 'iniciar_bot', return_value=processo), \
             patch.object(start, 'hospedagem_local_ativada', return_value=True), \
             patch.object(start, 'iniciar_hospedagem_local', return_value=processo) as iniciar, \
             patch.object(start.time, 'sleep', side_effect=KeyboardInterrupt):
            start.start_scripts()
        iniciar.assert_called_once()

    def test_exportacao_nao_inclui_dados_privados(self):
        import zipfile
        destino = Path(self.tmp.name)/'cliente.zip'
        gerenciador.exportar_pacote(destino)
        with zipfile.ZipFile(destino) as pacote:
            nomes = pacote.namelist()
            self.assertIn('bot_pai/gerenciador.py', nomes)
            self.assertIn('settings/credenciais.example.json', nomes)
            self.assertNotIn('settings/credenciais.json', nomes)
            self.assertFalse(any(n.startswith(('database/', 'historicos/', 'backups/')) for n in nomes))
        with self.assertRaises(ValueError):
            gerenciador.exportar_pacote(destino)

    def test_bootstrap_nao_inicia_motor_sem_licenca(self):
        with patch.object(filho_bootstrap, 'travar_instancia', return_value=Mock()), \
             patch.object(filho_bootstrap, 'informar_estado'), \
             patch.object(filho_bootstrap.Path, 'read_text', return_value='{}'), \
             patch.object(filho_bootstrap, 'consultar', side_effect=RuntimeError('vencida')), \
             patch.object(filho_bootstrap.runpy, 'run_path') as run:
            with self.assertRaises(RuntimeError):
                filho_bootstrap.main()
            run.assert_not_called()

    def test_bootstrap_usa_relogio_do_servidor(self):
        resposta = Mock()
        resposta.json.return_value = {'valido': True, 'expira_em': 200, 'servidor_em': 100}
        with patch.object(filho_bootstrap.requests, 'post', return_value=resposta):
            restante = filho_bootstrap.consultar(dict(api_url='https://site.test', bot_id='BF-AABBCCDD',
                                                     segredo='teste', runner_id='runner-A-123456789'))
        self.assertEqual(restante, 100)

    def test_motor_real_inicia_com_dados_zerados_e_sem_rede(self):
        path = gerenciador.preparar(self.bot, 'https://site.test', 'runner-A-123456789')
        code = '''import os,socket,time,json
os.environ['BOTPAI_FILHO']='1'
os.environ['BOTPAI_PAINEL_URL']='https://site.test/botpai'
import telebot,requests
from telebot import apihelper,types
sent=[]
update={'update_id':1,'message':{'message_id':10,'date':int(time.time()),'from':{'id':234567890,'is_bot':False,'first_name':'Cliente','username':'cliente_teste'},'chat':{'id':234567890,'type':'private','first_name':'Cliente','username':'cliente_teste'},'text':'/start','entities':[{'type':'bot_command','offset':0,'length':6}]}}
class R:
 status_code=200
 text='{}'
 content=b'{}'
 def __init__(self,result):self.result=result
 def json(self):return {'ok':True,'result':self.result}
def sender(method,url,params=None,**kw):
 if url.endswith('/getMe'):return R({'id':222222222,'is_bot':True,'first_name':'Loja','username':'loja_teste_bot'})
 if url.endswith('/getUpdates'):return R([update])
 if url.endswith('/sendMessage'):
  sent.append((params or {}).get('text',''))
  return R({'message_id':1,'date':int(time.time()),'chat':{'id':123456789,'type':'private'},'text':(params or {}).get('text','')})
 return R(True)
apihelper.CUSTOM_REQUEST_SENDER=sender
requests.sessions.Session.request=lambda *a,**k:R({})
def bloquear(*a,**k):raise OSError('Rede desativada no teste')
socket.socket.connect=bloquear
def polling(self,*a,**k):
 self.threaded=False
 self.process_new_updates(self.get_updates(timeout=1))
 assert any('Minha loja' in s for s in sent),sent
 assert json.load(open('.estado.json'))['pronto'] is True
 print('MOTOR_FILHO_INICIADO',flush=True)
 print('COMANDO_START_RESPONDIDO',flush=True)
 os._exit(0)
telebot.TeleBot.polling=polling
import runpy
runpy.run_path('bot.py',run_name='__main__')
'''
        response = subprocess.run([sys.executable, '-u', '-c', code], cwd=path,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertIn('MOTOR_FILHO_INICIADO', response.stdout)
        self.assertIn('COMANDO_START_RESPONDIDO', response.stdout)


if __name__ == '__main__':
    unittest.main()
