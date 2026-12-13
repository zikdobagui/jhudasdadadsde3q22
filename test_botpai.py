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
                            ('CRED_PATH', str(cred)), ('_tentativas', {})]:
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
        with self.assertRaises(servidor.ErroBotPai):
            servidor.resgatar(dict(key=keys[0], token='222222222:'+'b'*35,
                dono_id='987654321', nome_loja='Loja'), 'teste', 'https://site.test', 123456789)
        self.assertIsNone(servidor.listar_keys()[0]['usada_em'])

    def test_painel_nao_pode_mudar_dono_ou_vazar_pagamentos(self):
        bot = self.criar()
        with self.assertRaises(servidor.ErroBotPai):
            servidor.editar({**self.auth(bot), 'dono_id': '987654321'}, 'teste')
        servidor.editar({**self.auth(bot), 'config': {'token_mp': 'segredo-pagamento'}}, 'teste')
        publico = servidor.painel(self.auth(bot), 'teste')
        self.assertNotIn('segredo-pagamento', json.dumps(publico))
        self.assertTrue(publico['credenciais_configuradas']['token_mp'])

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
                self.assertEqual(requests.post(url+'/api/botpai/resgatar', json=body, timeout=10).status_code, 401)
                response = requests.post(url+'/api/botpai/resgatar', json={**body, 'sessao': 'sessao-teste'}, timeout=10)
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

    def test_runtime_limpo_e_preserva_clientes_ao_reiniciar(self):
        path = gerenciador.preparar(self.bot, 'https://site.test', 'runner-A-123456789')
        cred = json.loads((path/'settings/credenciais.json').read_text(encoding='utf-8'))
        self.assertEqual(cred['api-bot'], self.bot['token'])
        self.assertEqual(cred['id_dono'], 123456789)
        self.assertEqual(cred['token_mp'], '')
        self.assertEqual(cred['central_stock_api_key'], '')
        self.assertFalse((path/'image.jpg').exists())
        self.assertFalse((path/'webapp_static').exists())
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
        code = '''import os,socket
os.environ['BOTPAI_FILHO']='1'
os.environ['BOTPAI_PAINEL_URL']='https://site.test/botpai'
import telebot,requests
from telebot import apihelper
class R:
 status_code=200
 text='{}'
 content=b'{}'
 def json(self):return {'ok':True,'result':{'id':222222222,'is_bot':True,'first_name':'Loja','username':'loja_teste_bot'}}
apihelper.CUSTOM_REQUEST_SENDER=lambda *a,**k:R()
requests.sessions.Session.request=lambda *a,**k:R()
def bloquear(*a,**k):raise OSError('Rede desativada no teste')
socket.socket.connect=bloquear
def polling(*a,**k):
 print('MOTOR_FILHO_INICIADO',flush=True)
 os._exit(0)
telebot.TeleBot.polling=polling
import runpy
runpy.run_path('bot.py',run_name='__main__')
'''
        response = subprocess.run([sys.executable, '-u', '-c', code], cwd=path,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertIn('MOTOR_FILHO_INICIADO', response.stdout)


if __name__ == '__main__':
    unittest.main()
