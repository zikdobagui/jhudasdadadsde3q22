"""Painel do Bot Pai: sessão do dono, clientes do filho, comandos remotos e o worker do filho."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import botpai_servidor as servidor
import botpai_filho_sync as filho_sync


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cred = Path(self.tmp.name) / 'cred.json'
        cred.write_text(json.dumps({'api-bot': '111111111:' + 'a' * 35, 'botpai_runner_key': 'master-teste',
                                    'link_suporte': 'https://t.me/suporte_loja'}), encoding='utf-8')
        for name, value in [('DB_PATH', str(Path(self.tmp.name) / 'botpai.db')),
                            ('CRED_PATH', str(cred)), ('_tentativas', {}), ('_codigos_dono', {}),
                            ('FOTOS_DIR', str(Path(self.tmp.name) / 'fotos'))]:
            p = patch.object(servidor, name, value)
            p.start()
            self.addCleanup(p.stop)
        for alvo, valor in ((servidor.requests, 'get'), (servidor, '_avisar')):
            p = patch.object(alvo, valor, return_value=SimpleNamespace(
                status_code=200, json=lambda: {'ok': True, 'result': {'username': 'loja_teste_bot'}}))
            p.start()
            self.addCleanup(p.stop)
        self.runner = {'runner_key': 'master-teste', 'runner_id': 'runner-A-123456789'}

    def criar(self, owner=123456789, token_id=222222222, verificado=True):
        keys, _ = servidor.gerar_keys('1d')
        return servidor.resgatar({'key': keys[0], 'token': str(token_id) + ':' + 'b' * 35, 'dono_id': str(owner),
                                  'nome_loja': 'Loja teste', 'estoque_modo': 'proprio'},
                                 'teste', 'https://site.test', usuario_id=owner if verificado else None)

    def auth(self, bot):
        return {'bot_id': bot['bot_id'], 'chave': bot['chave']}

    def filho(self, bot):
        config = next(b for b in servidor.runner_sync(self.runner, 'https://site.test')['bots']
                      if b['id'] == bot['bot_id'])
        return {'bot_id': bot['bot_id'], 'segredo': config['segredo'], 'runner_id': self.runner['runner_id']}


class SessaoDonoTests(Base):
    def test_sessao_do_dono_verificado_substitui_a_chave(self):
        bot = self.criar()
        so_id = {'bot_id': bot['bot_id']}
        self.assertEqual(servidor.tratar('/api/botpai/painel', so_id, 'ip', '', 123456789)['id'], bot['bot_id'])
        servidor.tratar('/api/botpai/acao', {**so_id, 'acao': 'desligar'}, 'ip', '', 123456789)
        for usuario in (None, 987654321):
            with self.assertRaises(servidor.ErroBotPai) as erro:
                servidor.tratar('/api/botpai/painel', so_id, 'ip', '', usuario)
            self.assertEqual(erro.exception.status, 401)
        self.assertEqual(servidor.painel({**so_id, 'chave': 'errada'}, 'ip', 123456789)['id'], bot['bot_id'])

    def test_dono_nao_verificado_precisa_da_chave(self):
        bot = self.criar(verificado=False)
        with self.assertRaises(servidor.ErroBotPai) as erro:
            servidor.painel({'bot_id': bot['bot_id']}, 'ip', 123456789)
        self.assertEqual(erro.exception.status, 401)
        self.assertFalse(servidor.painel(self.auth(bot), 'ip')['dono_verificado'])

    def test_webapp_passa_sessao_para_todas_as_rotas_e_ignora_401(self):
        import webapp
        h = object.__new__(webapp._H)
        h.client_address = ('127.0.0.1', 0)
        h._resp = Mock()

        def chamar(rota, corpo, auth):
            body = json.dumps(corpo).encode()
            h.headers, h.path, h.rfile = {'Content-Length': str(len(body))}, rota, BytesIO(body)
            with patch('whatsapp_api.handle', return_value=False), patch.object(webapp, '_auth', side_effect=auth), \
                    patch.object(servidor, 'tratar', return_value={'ok': True}) as tratar:
                h.do_POST()
            return tratar
        tratar = chamar('/api/botpai/clientes', {'sessao': 's', 'bot_id': 'BF-1'},
                        lambda *a: SimpleNamespace(id=555555))
        self.assertEqual(tratar.call_args.args[-1], 555555)
        tratar = chamar('/api/botpai/painel', {'sessao': 'x'},
                        Mock(side_effect=webapp.Erro('Sessão expirada.', 401)))
        self.assertIsNone(tratar.call_args.args[-1])
        self.assertEqual(h._resp.call_args.args[0], 200)

    def test_painel_traz_campos_novos(self):
        bot = self.criar()
        info = servidor.painel(self.auth(bot), 'ip')
        self.assertEqual(info['suporte_url'], 'https://t.me/suporte_loja')
        self.assertAlmostEqual(info['servidor_em'], time.time(), delta=5)
        self.assertLessEqual(info['criado_em'], info['servidor_em'])
        self.assertIsNone(info['clientes_resumo'])
        for campo in ('expira_em', 'expira_texto', 'dias_restantes'):
            self.assertIn(campo, info)
        servidor.filho_sync({**self.filho(bot), 'resumo': {'clientes': 3, 'vendas_valor': 9.5}})
        self.assertEqual(servidor.painel(self.auth(bot), 'ip')['clientes_resumo']['clientes'], 3)

    def test_revenda_traz_prazo_e_link_do_painel(self):
        import revenda
        base = Path(self.tmp.name)
        (base / 'database').mkdir()
        with patch.object(servidor, 'DB_PATH', str(base / 'database/botpai.db')), patch.object(revenda, 'BASE', base):
            bot = self.criar()
            item = revenda._bots(123456789)[0]
        self.assertEqual(item['painel_url'], f'/botpai#id={bot["bot_id"]}&dono=1')
        self.assertGreater(item['dias_restantes'], 0.9)
        self.assertIs(item['online'], False)
        self.assertIsInstance(item['expira_em'], float)
        self.assertNotIn('chave', json.dumps(item))


class FilhoSyncTests(Base):
    def clientes(self, n):
        return [{'id': str(100000 + i), 'nome': f'Cliente {i}', 'username': f'user{i}', 'saldo': i,
                 'compras': i % 3, 'gasto': float(i), 'banido': i == 7, 'ultima_compra': None} for i in range(n)]

    def test_sync_exige_licenca_valida(self):
        bot = self.criar()
        lic = self.filho(bot)
        for errado in ({**lic, 'segredo': 'x' * 40}, {**lic, 'runner_id': 'outro-runner-123456'}):
            with self.assertRaises(servidor.ErroBotPai) as erro:
                servidor.filho_sync(errado)
            self.assertEqual(erro.exception.status, 403)
        self.assertEqual(servidor.filho_sync(lic), {'ok': True, 'intervalo': 15, 'comandos': []})

    def test_snapshot_paginacao_busca_e_pedido_de_atualizacao(self):
        bot = self.criar()
        lic = self.filho(bot)
        vazio = servidor.clientes(self.auth(bot), 'ip')
        self.assertIsNone(vazio['atualizado_em'])
        self.assertEqual((vazio['total'], vazio['paginas'], vazio['clientes']), (0, 1, []))
        lixo = [{'id': 'abc'}, 'x', {'id': '1' * 30}]
        resposta = servidor.filho_sync({**lic, 'resumo': {'clientes': 120, 'banidos': 1},
                                        'clientes': self.clientes(120) + lixo})
        # O retrato enviado já atende o pedido automático feito pelo painel vazio.
        self.assertEqual(resposta['comandos'], [])
        dados = servidor.clientes({**self.auth(bot), 'pagina': 3}, 'ip')
        self.assertEqual((dados['total'], dados['paginas'], dados['pagina'], len(dados['clientes'])), (120, 3, 3, 20))
        self.assertEqual(servidor.clientes(self.auth(bot), 'ip')['clientes'][0]['id'], '100119')
        self.assertEqual(dados['resumo']['clientes'], 120)
        self.assertFalse(dados['online'])
        achados = servidor.clientes({**self.auth(bot), 'busca': 'USER11'}, 'ip')
        self.assertEqual({c['username'] for c in achados['clientes']}, {'user11'} | {f'user11{i}' for i in range(10)})
        self.assertEqual(servidor.clientes({**self.auth(bot), 'busca': '100007'}, 'ip')['clientes'][0]['banido'], True)
        self.assertEqual(servidor.clientes({**self.auth(bot), 'pagina': 99}, 'ip')['pagina'], 3)
        # Retrato velho: pede sincronizar uma vez só, sem poluir o histórico do painel.
        con = servidor._con()
        con.execute('UPDATE filho_snapshot SET atualizado_em=?', (time.time() - 120,))
        con.commit()
        con.close()
        servidor.clientes(self.auth(bot), 'ip')
        servidor.clientes(self.auth(bot), 'ip')
        self.assertEqual(len(servidor.filho_sync(lic)['comandos']), 1)
        self.assertEqual(servidor.comandos(self.auth(bot), 'ip')['comandos'], [])

    def test_snapshot_limita_quantidade(self):
        bot = self.criar()
        servidor.filho_sync({**self.filho(bot), 'clientes': self.clientes(5003)})
        self.assertEqual(servidor.clientes(self.auth(bot), 'ip')['total'], 5000)

    def test_comando_entregue_uma_vez_e_resultado_aplicado(self):
        bot = self.criar()
        lic = self.filho(bot)
        criado = servidor.comando({**self.auth(bot), 'tipo': 'saldo', 'user_id': '123456', 'valor': 10}, 'ip')
        self.assertEqual(criado['comando']['status'], 'pendente')
        self.assertEqual(criado['comando']['resumo'], 'Saldo +R$ 10,00 para 123456')
        entregues = servidor.filho_sync(lic)['comandos']
        self.assertEqual(entregues, [{'id': criado['comando']['id'], 'tipo': 'saldo',
                                      'dados': {'user_id': '123456', 'valor': 10.0}}])
        self.assertEqual(servidor.filho_sync(lic)['comandos'], [])
        self.assertEqual(servidor.comandos(self.auth(bot), 'ip')['comandos'][0]['status'], 'enviado')
        servidor.filho_sync({**lic, 'resultados': [
            {'id': entregues[0]['id'], 'status': 'feito', 'resultado': {'saldo': 25.5, 'x' * 50: 'y' * 500}},
            {'id': 999, 'status': 'feito'}, 'lixo']})
        item = servidor.comandos(self.auth(bot), 'ip')['comandos'][0]
        self.assertEqual(item['status'], 'feito')
        self.assertEqual(item['resultado']['saldo'], 25.5)
        self.assertTrue(all(len(k) <= 30 and len(str(v)) <= 200 for k, v in item['resultado'].items()))
        self.assertIsNotNone(item['feito_em'])
        # Outro bot não mexe nos comandos deste.
        outro = self.criar(owner=987654321, token_id=333333333)
        servidor.filho_sync({**self.filho(outro), 'resultados': [{'id': entregues[0]['id'], 'status': 'erro'}]})
        self.assertEqual(servidor.comandos(self.auth(bot), 'ip')['comandos'][0]['status'], 'feito')

    def test_validacao_de_comandos(self):
        bot = self.criar()
        base = self.auth(bot)

        def erro(**campos):
            with self.assertRaises(servidor.ErroBotPai) as e:
                servidor.comando({**base, **campos}, 'ip')
            return e.exception
        msg = servidor.comando({**base, 'tipo': 'mensagem', 'alvo': 'cliente', 'user_id': '123456',
                                'texto': '<b>Oi</b> <script>x</script><a href="javascript:a">l</a>'
                                         '<a href="https://t.me/x">ok</a> <i>sem fechar'}, 'ip')
        self.assertEqual(msg['comando']['resumo'], 'Mensagem para 123456')
        dados = servidor.filho_sync(self.filho(bot))['comandos'][0]['dados']
        self.assertEqual(dados['texto'], '<b>Oi</b> &lt;script&gt;x&lt;/script&gt;&lt;a href="javascript:a"&gt;l'
                                         '&lt;/a&gt;<a href="https://t.me/x">ok</a> <i>sem fechar</i>')
        self.assertEqual(erro(tipo='mensagem', alvo='todos', texto='').status, 400)
        erro(tipo='mensagem', alvo='todos', texto='x' * 3501)
        erro(tipo='mensagem', alvo='cliente', texto='oi', user_id='abc')
        erro(tipo='mensagem', alvo='todos', texto='oi', botao_texto='Abrir', botao_url='http://site')
        erro(tipo='mensagem', alvo='todos', texto='oi', botao_url='https://site')
        erro(tipo='mensagem', alvo='todos', texto='oi', botao_texto='x' * 41, botao_url='https://site')
        erro(tipo='mensagem', alvo='grupo', texto='oi')
        for valor in (0, 100000.01, -100001, 'abc', None):
            erro(tipo='saldo', user_id='123456', valor=valor)
        self.assertEqual(servidor.comando({**base, 'tipo': 'saldo', 'user_id': '123456', 'valor': '-5,5'}, 'ip')
                         ['comando']['resumo'], 'Saldo -R$ 5,50 para 123456')
        erro(tipo='banir', user_id='')
        erro(tipo='apagar_tudo')
        self.assertEqual(servidor.comando({**base, 'tipo': 'banir', 'user_id': '123456'}, 'ip')['comando']['resumo'],
                         'Banir 123456')
        # Um envio para todos por vez.
        ok = servidor.comando({**base, 'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'Promo',
                               'botao_texto': 'Abrir', 'botao_url': 'tg://resolve?domain=x'}, 'ip')
        self.assertEqual(ok['comando']['resumo'], 'Mensagem para todos os clientes')
        dup = erro(tipo='mensagem', alvo='todos', texto='De novo')
        self.assertEqual((dup.status, dup.msg), (409, 'Já existe um envio em andamento.'))
        # Sincronizar não duplica.
        a = servidor.comando({**base, 'tipo': 'sincronizar'}, 'ip')['comando']['id']
        self.assertEqual(servidor.comando({**base, 'tipo': 'sincronizar'}, 'ip')['comando']['id'], a)
        self.assertIn('Sincronizar clientes', [c['resumo'] for c in servidor.comandos(base, 'ip')['comandos']])
        # Licença vencida bloqueia.
        con = servidor._con()
        con.execute('UPDATE bots SET expira_em=?', (time.time() - 10,))
        con.commit()
        con.close()
        self.assertEqual(erro(tipo='banir', user_id='123456').status, 402)

    def test_limite_diario_de_envios_para_todos(self):
        bot = self.criar()
        lic = self.filho(bot)
        for _ in range(servidor.BROADCASTS_DIA):
            cid = servidor.comando({**self.auth(bot), 'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'x'},
                                   'ip')['comando']['id']
            servidor.filho_sync({**lic, 'resultados': [{'id': cid, 'status': 'feito', 'resultado': {}}]})
            servidor._tentativas.clear()
        with self.assertRaises(servidor.ErroBotPai) as erro:
            servidor.comando({**self.auth(bot), 'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'x'}, 'ip')
        self.assertEqual(erro.exception.status, 429)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pasta = Path(self.tmp.name)
        hoje = time.strftime('%d/%m/%Y às %H:%M:%S')
        self.usuarios = {
            '111111': {'id': 111111, 'username': 'ana', 'first_name': 'Ana', 'banned': 'False', 'saldo': 5.0,
                       'compras': [{'valor': '10.50', 'data': hoje}, {'valor': 4, 'data': '01/01/2020 as 10:00:00'}]},
            '222222': {'id': 222222, 'username': 'User222222', 'banned': 'True', 'saldo': 1, 'compras': []},
            '333333': {'id': 333333, 'username': 'bia', 'banned': 'False', 'saldo': 0, 'compras': []},
        }
        for uid, dados in self.usuarios.items():
            (self.pasta / f'{uid}.json').write_text(json.dumps(dados), encoding='utf-8')
        db = SimpleNamespace(
            load_user_data=lambda uid: json.loads((self.pasta / f'{uid}.json').read_text(encoding='utf-8'))
            if (self.pasta / f'{uid}.json').exists() else None,
            update_user_balance=Mock(return_value=True))
        self.api = SimpleNamespace(InfoUser=SimpleNamespace(saldo=Mock(return_value=15.0), dar_ban=Mock(),
                                                            tirar_ban=Mock()))
        self.bot = Mock()
        self.post = Mock()
        self.sinc = filho_sync.Sincronizador(self.bot, {'api_url': 'https://site.test/', 'bot_id': 'BF-1',
                                                        'segredo': 's' * 40, 'runner_id': 'r' * 20},
                                             database=db, api=self.api, post=self.post,
                                             pasta_usuarios=str(self.pasta), dormir=lambda s: None,
                                             eventos=False)  # Natal/SAC: test_botpai_eventos.py
        self.db = db

    def resposta(self, comandos=(), status=200):
        return SimpleNamespace(status_code=status, json=lambda: {'ok': True, 'intervalo': 15,
                                                                 'comandos': list(comandos)})

    def test_snapshot_resumo(self):
        resumo, clientes = filho_sync.montar_snapshot(self.sinc.cache)
        self.assertEqual(resumo['clientes'], 3)
        self.assertEqual(resumo['banidos'], 1)
        self.assertEqual((resumo['vendas_qtd'], resumo['vendas_valor']), (2, 14.5))
        self.assertEqual((resumo['vendas_hoje_qtd'], resumo['vendas_hoje_valor']), (1, 10.5))
        self.assertEqual((resumo['vendas_7d_valor'], resumo['clientes_7d']), (10.5, 1))
        self.assertEqual(clientes[0]['id'], '111111')
        self.assertEqual(clientes[0]['nome'], 'Ana')
        self.assertIsNotNone(clientes[0]['ultima_compra'])
        self.assertEqual(next(c for c in clientes if c['id'] == '222222')['username'], '')

    def test_ciclo_executa_comandos_e_reporta(self):
        self.post.return_value = self.resposta([
            {'id': 1, 'tipo': 'saldo', 'dados': {'user_id': '111111', 'valor': 10}},
            {'id': 2, 'tipo': 'banir', 'dados': {'user_id': '333333'}},
            {'id': 3, 'tipo': 'desbanir', 'dados': {'user_id': '999999'}},
            {'id': 4, 'tipo': 'mensagem', 'dados': {'alvo': 'cliente', 'user_id': '111111', 'texto': '<b>Oi</b>',
                                                    'botao_texto': 'Abrir', 'botao_url': 'https://t.me/x'}},
            {'id': 5, 'tipo': 'sincronizar', 'dados': {}},
        ])
        self.assertEqual(self.sinc.ciclo(), 1)  # sincronizar pede o retrato logo em seguida
        corpo = self.post.call_args.kwargs['json']
        self.assertEqual(self.post.call_args.args[0], 'https://site.test/api/botpai/filho-sync')
        self.assertEqual(len(corpo['clientes']), 3)
        self.db.update_user_balance.assert_called_once_with('111111', 10.0)
        self.api.InfoUser.dar_ban.assert_called_once_with('333333')
        self.api.InfoUser.tirar_ban.assert_not_called()
        args, kwargs = self.bot.send_message.call_args
        self.assertEqual((args, kwargs['parse_mode']), ((111111, '<b>Oi</b>'), 'HTML'))
        self.assertEqual(kwargs['reply_markup'].keyboard[0][0].url, 'https://t.me/x')
        status = {r['id']: (r['status'], r['resultado']) for r in self.sinc.resultados}
        self.assertEqual(status[1], ('feito', {'saldo': 15.0}))
        self.assertEqual(status[2][0], 'feito')
        self.assertEqual(status[3][0], 'erro')
        self.assertEqual(status[4], ('feito', {'enviados': 1, 'falhas': 0, 'total': 1}))
        # Próximo ciclo manda os resultados e o retrato; o mesmo comando não roda duas vezes.
        self.post.return_value = self.resposta([{'id': 1, 'tipo': 'saldo', 'dados': {'user_id': '111111', 'valor': 10}}])
        self.sinc.ciclo()
        corpo = self.post.call_args.kwargs['json']
        self.assertEqual(len(corpo['resultados']), 5)
        self.assertIn('resumo', corpo)
        self.assertEqual(self.sinc.resultados, [])
        self.db.update_user_balance.assert_called_once()
        # Sem novidade: sem retrato até passar 60 s.
        self.post.return_value = self.resposta()
        self.sinc.ciclo()
        self.assertNotIn('clientes', self.post.call_args.kwargs['json'])

    def test_envio_para_todos_pula_banidos_e_conta_falhas(self):
        self.bot.send_message.side_effect = [Mock(), Exception('bloqueado')]
        self.sinc._broadcast(9, {'alvo': 'todos', 'texto': 'Promo'})
        enviados = sorted(c.args[0] for c in self.bot.send_message.call_args_list)
        self.assertEqual(enviados, [111111, 333333])
        self.assertEqual(self.sinc.resultados, [{'id': 9, 'status': 'feito',
                                                 'resultado': {'enviados': 1, 'falhas': 1, 'total': 2}}])

    def test_falha_de_rede_guarda_resultados_e_espera_mais(self):
        self.sinc._resultado(1, 'feito', {})
        self.post.side_effect = OSError('sem rede')
        primeira = self.sinc.ciclo()
        self.assertGreater(self.sinc.ciclo(), primeira)
        self.assertEqual(len(self.sinc.resultados), 1)
        self.post.side_effect = None
        self.post.return_value = self.resposta(status=403)
        self.sinc.ciclo()
        self.assertEqual(len(self.sinc.resultados), 1)
        self.post.return_value = self.resposta()
        self.assertEqual(self.sinc.ciclo(), 15)
        self.assertEqual(self.sinc.resultados, [])


if __name__ == '__main__':
    unittest.main()
