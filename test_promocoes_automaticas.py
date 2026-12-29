"""Agenda promocional com relógio controlado, usuários temporários e Telegram simulado."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import promocoes_automaticas as promo


def instante(iso):
    return datetime.fromisoformat(iso).timestamp()


class ErroTelegram(Exception):
    def __init__(self, codigo, descricao, retry_after=None):
        super().__init__(descricao)
        self.error_code = codigo
        self.description = descricao
        self.result_json = {'error_code': codigo, 'description': descricao}
        if retry_after is not None:
            self.result_json['parameters'] = {'retry_after': retry_after}


class PromocoesAutomaticasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.users = self.root/'users'
        self.users.mkdir()
        self.agora = instante('2026-12-16T15:00:00+00:00')  # 12h em Brasília
        for nome, valor in (('CONFIG_PATH', self.root/'config.json'),
                            ('DB_PATH', self.root/'estado.db'), ('USERS_DIR', self.users)):
            p = patch.object(promo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(promo.time, 'time', side_effect=lambda: self.agora)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(promo.random, 'uniform', side_effect=lambda a, b: a)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(promo.random, 'choice', side_effect=lambda lista: lista[0])
        p.start()
        self.addCleanup(p.stop)
        self.bot = Mock()

    def usuario(self, uid=123456789, **dados):
        dados = {'id': uid, 'nome': 'Ana', 'username': 'ana_teste', 'banned': 'False', **dados}
        (self.users/f'{uid}.json').write_text(json.dumps(dados), encoding='utf-8')

    def ativar(self, **dados):
        return promo.salvar_config({'ativo': True, **dados})

    def status(self):
        return promo.estado(agora=self.agora)['status']

    def vencer_agenda(self):
        agenda = self.status().get('proximo_envio')
        self.assertIsNotNone(agenda)
        self.agora = max(self.agora, float(agenda))
        return promo.ciclo(self.bot, agora=self.agora)

    def test_desativado_por_padrao_e_sem_envios_ao_ativar(self):
        self.usuario()
        self.assertIs(promo.configuracao()['ativo'], False)
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_not_called()
        self.ativar()
        self.assertGreater(self.status()['proximo_envio'], self.agora)
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_not_called()
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()

    def test_um_cliente_por_intervalo_e_agenda_persistida(self):
        self.usuario(123456789)
        self.usuario(987654321)
        self.ativar()
        agenda = self.status()['proximo_envio']
        self.assertEqual(promo.estado(agora=self.agora)['status']['proximo_envio'], agenda)
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()
        proxima = self.status()['proximo_envio']
        self.assertGreater(proxima, self.agora)
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_called_once()
        # Novo objeto bot simula a nova instância; agenda vem do banco, sem rajada.
        outro = Mock()
        promo.ciclo(outro, agora=self.agora)
        outro.send_message.assert_not_called()

    def test_cliente_nao_recebe_novamente_antes_do_cooldown(self):
        self.usuario()
        self.ativar(intervalo_cliente_horas=24)
        self.vencer_agenda()
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()
        self.agora += 24*3600
        promo.ciclo(self.bot, agora=self.agora)
        self.assertEqual(self.bot.send_message.call_count, 2)

    def test_limite_diario_e_dia_calculado_em_brasilia(self):
        for uid in (123456789, 223456789, 323456789):
            self.usuario(uid)
        self.ativar(limite_diario=1)
        self.vencer_agenda()
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()
        self.assertEqual(self.status()['enviados_hoje'], 1)
        # 00h30 UTC ainda é o dia anterior em Brasília.
        self.agora = instante('2026-12-17T00:30:00+00:00')
        self.assertEqual(self.status()['enviados_hoje'], 1)
        # O próximo dia útil reinicia a contagem local.
        self.agora = instante('2026-12-17T15:00:00+00:00')
        self.assertEqual(self.status()['enviados_hoje'], 0)
        promo.ciclo(self.bot, agora=self.agora)
        self.assertEqual(self.bot.send_message.call_count, 2)

    def test_janela_diurna_impede_envio_noturno_e_catchup(self):
        self.usuario()
        self.ativar()
        self.agora = instante('2026-12-17T01:00:00+00:00')  # 22h Brasília
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_not_called()
        proxima = datetime.fromtimestamp(self.status()['proximo_envio'], tz=timezone.utc)
        self.assertGreaterEqual(proxima.hour, 12)  # abre às 09h Brasília
        self.agora = instante('2026-12-17T15:00:00+00:00')
        for _ in range(5):
            promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_called_once()

    def test_ids_invalidos_banidos_optout_e_json_corrompido_excluidos(self):
        self.usuario(-1)
        self.usuario(10**13+123)
        self.usuario(223456789, banned='True')
        self.usuario(323456789, banned=True)
        self.usuario(423456789)
        promo.definir_preferencia(423456789, False)
        # ID no conteúdo diverge do nome de arquivo.
        (self.users/'523456789.json').write_text(json.dumps({'id': 623456789}), encoding='utf-8')
        (self.users/'invalido.json').write_text('{', encoding='utf-8')
        self.usuario(123456789)
        self.ativar()
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()
        args, kwargs = self.bot.send_message.call_args
        self.assertEqual(int(kwargs.get('chat_id', args[0] if args else 0)), 123456789)

    def test_optout_persistente_e_optin_devolve_elegibilidade(self):
        self.usuario()
        promo.definir_preferencia(123456789, False)
        self.ativar()
        self.vencer_agenda()
        self.bot.send_message.assert_not_called()
        self.assertEqual(self.status()['optouts'], 1)
        promo.definir_preferencia(123456789, True)
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()

    def test_texto_editado_e_desativacao_nao_disparam_envio(self):
        self.usuario()
        self.ativar(texto='Oferta inicial')
        agenda = self.status()['proximo_envio']
        promo.salvar_config({'texto': 'Nova oferta <b>literal</b> & {nome}'})
        self.assertEqual(self.status()['proximo_envio'], agenda)
        self.vencer_agenda()
        args, kwargs = self.bot.send_message.call_args
        texto = kwargs.get('text', args[1] if len(args) > 1 else '')
        self.assertIn('Nova oferta <b>literal</b> &', texto)
        self.assertNotIn('HTML', str(kwargs.get('parse_mode') or ''))
        markup = kwargs.get('reply_markup')
        if hasattr(markup, 'to_dict'):
            markup = markup.to_dict()
        self.assertIn('promo_auto:parar', json.dumps(markup))
        promo.salvar_config({'ativo': False})
        self.agora += 7*86400
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_called_once()

    def test_alterar_intervalo_reagenda_sem_ignorar_espera_do_telegram(self):
        self.usuario()
        self.ativar(intervalo_min_minutos=15, intervalo_max_minutos=15)
        antiga = self.status()['proximo_envio']
        promo.salvar_config({'intervalo_min_minutos': 1440, 'intervalo_max_minutos': 1440})
        self.assertGreaterEqual(self.status()['proximo_envio'], self.agora + 86400)
        self.agora = float(antiga)
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_not_called()
        self.bot.send_message.side_effect = ErroTelegram(429, 'Too Many Requests', retry_after=7200)
        self.vencer_agenda()
        espera_telegram = self.status()['proximo_envio']
        promo.salvar_config({'intervalo_min_minutos': 15, 'intervalo_max_minutos': 15})
        self.assertGreaterEqual(self.status()['proximo_envio'], espera_telegram)
        self.bot.send_message.assert_called_once()

    def test_nome_repetido_respeita_limite_utf16_sem_cortar_emoji(self):
        self.usuario(nome='🦄' * 80)
        self.ativar(texto='Oferta: ' + '{nome}' * 200)
        self.vencer_agenda()
        args, kwargs = self.bot.send_message.call_args
        texto = kwargs.get('text', args[1] if len(args) > 1 else '')
        self.assertTrue(texto.startswith('Oferta: '))
        self.assertNotIn('{nome}', texto)
        # Codificar sem errors=ignore também detecta pares substitutos quebrados.
        self.assertLessEqual(len(texto.encode('utf-16-le')) // 2, 4000)
        self.assertGreater(texto.count('🦄'), 200)

    def test_concorrencia_nao_duplica_reserva(self):
        self.usuario()
        self.usuario(987654321)
        self.ativar()
        self.agora = float(self.status()['proximo_envio'])
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: promo.ciclo(self.bot, agora=self.agora), range(6)))
        self.bot.send_message.assert_called_once()

    def test_duas_instancias_com_locks_distintos_respeitam_reserva_sqlite(self):
        self.usuario()
        self.usuario(987654321)
        self.ativar()
        self.agora = float(self.status()['proximo_envio'])
        spec = importlib.util.spec_from_file_location('promocoes_segunda_instancia_teste', promo.__file__)
        outro = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(outro)
        outro.CONFIG_PATH, outro.DB_PATH, outro.USERS_DIR = promo.CONFIG_PATH, promo.DB_PATH, promo.USERS_DIR
        self.assertIsNot(promo._lock, outro._lock)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda modulo: modulo.ciclo(self.bot, agora=self.agora), (promo, outro)))
        self.bot.send_message.assert_called_once()

    def test_429_respeita_retry_after_sem_reenvio_imediato(self):
        self.usuario()
        self.usuario(987654321)
        self.ativar()
        self.bot.send_message.side_effect = ErroTelegram(429, 'Too Many Requests', retry_after=7200)
        self.vencer_agenda()
        self.assertGreaterEqual(self.status()['proximo_envio'], self.agora+7200)
        for _ in range(3):
            promo.ciclo(self.bot, agora=self.agora+60)
        self.bot.send_message.assert_called_once()

    def test_403_nao_tenta_cliente_bloqueado_outra_vez(self):
        self.usuario()
        self.ativar()
        self.bot.send_message.side_effect = ErroTelegram(403, 'Forbidden: bot was blocked by the user')
        self.vencer_agenda()
        self.bot.send_message.side_effect = None
        self.agora += 4*86400
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_called_once()

    def test_erro_generico_nao_provoca_rajada(self):
        self.usuario()
        self.usuario(987654321)
        self.ativar()
        self.bot.send_message.side_effect = RuntimeError('falha temporária')
        self.vencer_agenda()
        for _ in range(5):
            promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_called_once()

    def test_validacao_e_limites_nao_gravam_configuracao_invalida(self):
        original = promo.configuracao()
        invalidas = [
            {'ativo': 'false'}, {'texto': ''}, {'texto': 'x'*1501},
            {'intervalo_min_minutos': 1}, {'intervalo_max_minutos': 1441},
            {'intervalo_min_minutos': 120, 'intervalo_max_minutos': 30},
            {'limite_diario': 101}, {'intervalo_cliente_horas': 1},
            {'hora_inicio': 22, 'hora_fim': 9}, {'hora_fim': 24},
        ]
        for dados in invalidas:
            with self.subTest(dados=dados):
                with self.assertRaises(ValueError):
                    promo.salvar_config(dados)
                self.assertEqual(promo.configuracao(), original)

    def test_painel_whitelist_config_e_log_sem_texto_promocional(self):
        import admin_painel as admin
        resultado = {'config': {'ativo': True, 'limite_diario': 20, 'intervalo_cliente_horas': 72},
                     'status': {}}
        with patch.object(promo, 'salvar_config', return_value=resultado) as salvar, \
             patch.object(admin, '_registrar') as registrar:
            retorno = admin.tratar({}, {}, 10**13, '/api/admin/promocoes/salvar',
                {'ativo': True, 'texto': 'PROMOCAO PRIVADA', 'token': 'nao-repassar', 'admin': True},
                SimpleNamespace(id=1, nome='Admin'))
        self.assertEqual(retorno, resultado)
        salvar.assert_called_once_with({'ativo': True, 'texto': 'PROMOCAO PRIVADA'})
        self.assertNotIn('PROMOCAO PRIVADA', str(registrar.call_args))
        self.assertNotIn('nao-repassar', str(registrar.call_args))

    def test_painel_estado_e_validacao_sem_envio(self):
        import admin_painel as admin
        u = SimpleNamespace(id=1, nome='Admin')
        with patch.object(promo, 'estado', return_value={'config': {'ativo': False}, 'status': {}}):
            retorno = admin.tratar({}, {}, 10**13, '/api/admin/promocoes/estado', {}, u)
            self.assertIs(retorno['config']['ativo'], False)
        with patch.object(promo, 'salvar_config', side_effect=ValueError('Intervalo inválido')):
            with self.assertRaises(admin.ErroAdmin) as erro:
                admin.tratar({}, {}, 10**13, '/api/admin/promocoes/salvar', {}, u)
            self.assertEqual(erro.exception.status, 400)
        self.bot.send_message.assert_not_called()

    def test_handlers_optout_agem_so_sobre_usuario_do_privado(self):
        class BotHandlers:
            def __init__(self):
                self.comandos, self.callbacks = {}, []
                self.reply_to = Mock()
                self.answer_callback_query = Mock()
                self.edit_message_reply_markup = Mock()

            def message_handler(self, commands, **kwargs):
                def registrar(fn):
                    for comando in commands:
                        self.comandos[comando] = fn
                    return fn
                return registrar

            def callback_query_handler(self, **kwargs):
                def registrar(fn):
                    self.callbacks.append(fn)
                    return fn
                return registrar

        bot = BotHandlers()
        promo.instalar_handlers(bot)
        promo.instalar_handlers(bot)
        self.assertEqual(len(bot.callbacks), 1)
        usuario = SimpleNamespace(id=123456789)
        mensagem = SimpleNamespace(chat=SimpleNamespace(type='private', id=usuario.id),
                                    message_id=10, from_user=usuario)
        chamada = SimpleNamespace(id='callback', data='promo_auto:parar', message=mensagem, from_user=usuario)
        bot.callbacks[0](chamada)
        self.assertEqual(self.status()['optouts'], 1)
        bot.comandos['receberpromocoes'](mensagem)
        self.assertEqual(self.status()['optouts'], 0)
        chamada.message.chat = SimpleNamespace(type='group', id=-100123456)
        bot.callbacks[0](chamada)
        self.assertEqual(self.status()['optouts'], 0)
        bot.answer_callback_query.assert_called()


class OfertasDeProdutosTests(PromocoesAutomaticasTests):
    """Repete a suíte da agenda no modo ofertas e confere o que é próprio dele."""
    def setUp(self):
        super().setUp()
        self.imagem = None
        self.saldos = {'central': 300, 'rl': 6}
        self.itens = [self.item('Netflix', 14.4, 12, 3)]
        p = patch.object(promo, '_ofertas_fns', (
            lambda: {'itens': self.itens, 'saldos': self.saldos},
            lambda nome: 'exibir_servico|' + nome, lambda nome: self.imagem, None))
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def item(nome, preco, custo, estoque, origem='central'):
        return {'nome': nome, 'preco': preco, 'custo': custo, 'estoque': estoque, 'origem': origem, 'duracao': 30}

    def ativar(self, **dados):
        return super().ativar(conteudo='produtos', **dados)

    def enviados(self):
        return sorted(c.args[0] for c in self.bot.send_message.call_args_list)

    def dois_clientes(self, **dados):
        self.usuario(123456789)
        self.usuario(987654321)
        self.ativar(**dados)

    # Nas ofertas a rodada vai para todos: os testes herdados de "um por vez" mudam aqui.
    def test_um_cliente_por_intervalo_e_agenda_persistida(self):
        self.dois_clientes(limite_diario=1)   # o limite diário não corta a rodada
        self.itens.append(self.item('Outro', 10, 5, 1))
        resultado = self.vencer_agenda()
        self.assertEqual(resultado['enviados'], 2)
        self.assertEqual(self.enviados(), [123456789, 987654321])
        self.assertTrue(all('Netflix' in c.args[1] for c in self.bot.send_message.call_args_list))
        self.vencer_agenda()   # ninguém recebe outra antes da pausa por cliente
        self.assertEqual(self.bot.send_message.call_count, 2)

    test_limite_diario_e_dia_calculado_em_brasilia = None

    def test_concorrencia_nao_duplica_reserva(self):
        self.dois_clientes()
        self.agora = float(self.status()['proximo_envio'])
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: promo.ciclo(self.bot, agora=self.agora), range(6)))
        self.assertEqual(self.enviados(), [123456789, 987654321])

    def test_duas_instancias_com_locks_distintos_respeitam_reserva_sqlite(self):
        self.dois_clientes()
        fila = [(123456789, 'Ana'), (987654321, 'Ana')]
        with ThreadPoolExecutor(max_workers=2) as pool:   # duas rodadas ao mesmo tempo, sem _lock entre elas
            list(pool.map(lambda _: promo._ofertar_a_todos(self.bot, fila, self.itens[0], self.agora, 0), range(2)))
        self.assertEqual(self.enviados(), [123456789, 987654321])

    def test_429_longo_adia_e_nao_gasta_a_vez_de_ninguem(self):
        self.dois_clientes()
        self.bot.send_message.side_effect = ErroTelegram(429, 'Too Many Requests', retry_after=7200)
        self.vencer_agenda()
        self.bot.send_message.assert_called_once()
        self.bot.send_message.side_effect = None
        self.bot.send_message.reset_mock()
        self.vencer_agenda()
        self.assertEqual(self.enviados(), [123456789, 987654321])

    def test_429_curto_espera_e_continua(self):
        self.dois_clientes()
        self.bot.send_message.side_effect = [ErroTelegram(429, 'Too Many Requests', retry_after=3), None, None]
        with patch.object(promo.time, 'sleep') as dormir:
            self.assertEqual(self.vencer_agenda()['enviados'], 2)
        dormir.assert_any_call(4)

    def test_erro_generico_nao_provoca_rajada(self):
        for i in range(8):
            self.usuario(123456780 + i)
        self.ativar()
        self.bot.send_message.side_effect = RuntimeError('sem rede')
        self.vencer_agenda()
        self.assertEqual(self.bot.send_message.call_count, promo.FALHAS_SEGUIDAS)

    def test_bloqueio_de_um_nao_para_a_rodada_e_desligar_para(self):
        self.dois_clientes()
        self.usuario(555555555)
        self.bot.send_message.side_effect = [ErroTelegram(403, 'Forbidden: bot was blocked by the user'), None, None]
        self.assertEqual(self.vencer_agenda()['enviados'], 2)
        self.agora += 4 * 86400
        self.bot.send_message.reset_mock()
        self.bot.send_message.side_effect = lambda *a, **k: promo.salvar_config({'ativo': False})
        promo.ciclo(self.bot, agora=self.agora)
        self.bot.send_message.assert_called_once()

    def test_foto_sobe_uma_vez_por_rodada(self):
        self.dois_clientes()
        self.imagem = str(self.root/'p.jpg')
        Path(self.imagem).write_bytes(b'x')
        self.bot.send_photo.return_value = SimpleNamespace(photo=[SimpleNamespace(file_id='abc')])
        self.vencer_agenda()
        self.assertEqual(self.bot.send_photo.call_count, 2)
        self.assertEqual(self.bot.send_photo.call_args_list[1].args[1], 'abc')

    def test_oferta_tem_preco_e_botao_que_abre_o_produto(self):
        self.usuario()
        self.ativar(texto='Oi {nome}!')
        self.vencer_agenda()
        args, kwargs = self.bot.send_message.call_args
        self.assertEqual(args[1], 'Oi Ana!\n\n🛍️ Netflix\n💰 R$ 14,40\n⏳ 30 dias\n📦 3 em estoque')
        botoes = [l[0] for l in kwargs['reply_markup'].to_dict()['inline_keyboard']]
        self.assertEqual((botoes[0]['text'], botoes[0]['callback_data']), ('🛒 Comprar por R$ 14,40', 'exibir_servico|Netflix'))
        self.assertEqual(botoes[-1]['callback_data'], 'promo_auto:parar')
        self.assertEqual(self.status()['ultimo_produto'], 'Netflix')

    def test_so_oferta_o_que_da_para_vender(self):
        self.itens = [self.item('Esgotado', 10, 5, 0), self.item('Sem saldo RL', 10, 7, 2, 'rl'),
                      self.item('Prejuizo', 4, 5, 2), self.item('Gratis', 0, 0, 2), self.item('Bom', 8, 6, 2, 'rl')]
        self.assertEqual([p['nome'] for p in promo._produtos_para_ofertar()], ['Bom'])
        # Saldo não informado ou estoque próprio (sem custo) não impede a oferta.
        self.saldos = {'rl': None}
        self.itens = [self.item('X', 10, 7, 2, 'rl'), {'nome': 'Proprio', 'preco': 5, 'custo': None, 'estoque': 1}]
        self.assertEqual(len(promo._produtos_para_ofertar()), 2)

    def test_sem_produto_nao_envia_nem_gasta_a_vez_do_cliente(self):
        self.usuario()
        itens, self.itens = self.itens, []
        self.ativar()
        self.assertEqual(self.vencer_agenda()['acao'], 'sem_produtos')
        self.bot.send_message.assert_not_called()
        self.assertTrue(self.status()['sem_produtos'])
        self.itens = itens
        self.assertEqual(self.vencer_agenda()['acao'], 'enviado')
        self.assertFalse(self.status()['sem_produtos'])

    def test_cliente_recebe_todos_os_produtos_antes_de_repetir(self):
        self.usuario()
        self.itens = [self.item(n, 10, 5, 1) for n in 'ABC']
        self.ativar(intervalo_cliente_horas=24)
        vistos = []
        for _ in range(5):
            self.vencer_agenda()
            vistos.append(self.status()['ultimo_produto'])
            self.agora += 24 * 3600
        self.assertEqual(vistos, list('ABCAB'))

    def test_imagem_do_produto_e_volta_para_texto_se_for_recusada(self):
        self.usuario()
        self.imagem = str(self.root/'p.jpg')
        Path(self.imagem).write_bytes(b'x')
        self.ativar(intervalo_cliente_horas=24)
        self.vencer_agenda()
        self.bot.send_photo.assert_called_once()
        self.bot.send_message.assert_not_called()
        self.bot.send_photo.side_effect = ErroTelegram(400, 'Bad Request: IMAGE_PROCESS_FAILED')
        self.agora += 24 * 3600
        self.assertEqual(self.vencer_agenda()['acao'], 'enviado')
        self.bot.send_message.assert_called_once()
        self.bot.send_photo.side_effect = ErroTelegram(403, 'Forbidden: bot was blocked by the user')
        self.agora += 24 * 3600
        self.assertEqual(self.vencer_agenda()['acao'], 'falha')
        self.bot.send_message.assert_called_once()
        self.assertEqual(self.status()['bloqueados'], 1)

    def test_banco_antigo_ganha_a_coluna_e_conteudo_invalido_e_recusado(self):
        con = sqlite3.connect(promo.DB_PATH)
        con.execute("CREATE TABLE envios(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, reservado_em REAL "
                    "NOT NULL, dia TEXT NOT NULL, status TEXT NOT NULL, erro TEXT NOT NULL DEFAULT '', finalizado_em REAL)")
        con.execute("INSERT INTO envios(user_id,reservado_em,dia,status) VALUES(1,1,'2026-12-16','enviado')")
        con.commit()
        con.close()
        self.assertEqual(self.status()['ultimo_produto'], '')
        self.assertEqual(self.status()['enviados_hoje'], 1)
        with self.assertRaises(ValueError):
            promo.salvar_config({'conteudo': 'outro'})
        self.assertEqual(promo.PADRAO['conteudo'], 'mensagens')   # ninguém muda de modo sozinho


class MensagensSorteadasTests(unittest.TestCase):
    def test_uma_mensagem_por_linha(self):
        cfg = promo._validar({'texto': '  Oi {nome}  \n\n🔥 Oferta\n'})
        self.assertEqual(cfg['texto'], 'Oi {nome}\n🔥 Oferta')
        self.assertEqual(promo._mensagens(cfg['texto']), ['Oi {nome}', '🔥 Oferta'])

    def test_limites_por_linha_e_quantidade(self):
        with self.assertRaises(ValueError):
            promo._validar({'texto': 'ok\n' + 'x' * 1501})
        with self.assertRaises(ValueError):
            promo._validar({'texto': '\n'.join(f'm{i}' for i in range(51))})
        self.assertEqual(len(promo._mensagens(promo._validar({'texto': '\n'.join(f'm{i}' for i in range(50))})['texto'])), 50)

    def test_padrao_tem_varias_mensagens(self):
        self.assertGreater(len(promo._mensagens(promo.PADRAO['texto'])), 1)


if __name__ == '__main__':
    unittest.main()
