# -*- coding: utf-8 -*-
"""Loja web dos bots filhos: proxy /loja/<BF-ID>/ do Bot Pai e registro da porta via filho-sync."""
import http.client
from io import BytesIO
import json
import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import botpai_servidor as servidor
import webapp
from test_botpai_clientes import Base

BF = 'BF-1234ABCD'


class _FilhoFalso(BaseHTTPRequestHandler):
    pedidos = []
    bot = BF

    def end_headers(self):
        self.send_header('X-Loja-Bot', _FilhoFalso.bot)
        super().end_headers()

    def log_message(self, *a):
        pass

    def _responder(self, corpo_req=b''):
        _FilhoFalso.pedidos.append({'metodo': self.command, 'path': self.path, 'corpo': corpo_req,
                                    'xff': self.headers.get('X-Forwarded-For'),
                                    'tipo': self.headers.get('Content-Type'),
                                    'prefixo': self.headers.get('X-Forwarded-Prefix')})
        if self.path == '/redireciona':
            self.send_response(302)
            self.send_header('Location', '/index.html')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        corpo = json.dumps({'filho': True, 'path': self.path}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('Content-Length', str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        self._responder()

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        self._responder(self.rfile.read(n))


def _servidor(handler):
    srv = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _porta_livre():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    porta = s.getsockname()[1]
    s.close()
    return porta


class ProxyLojaFilhoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.filho = _servidor(_FilhoFalso)
        cls.pai = _servidor(webapp._H)

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.filho, cls.pai):
            srv.shutdown()
            srv.server_close()

    def setUp(self):
        _FilhoFalso.pedidos.clear()
        _FilhoFalso.bot = BF
        webapp._loja_cache.clear()
        self.porta = self.filho.server_address[1]
        p = patch.object(webapp, '_loja_porta', side_effect=lambda b: self.porta if b == BF else None)
        p.start()
        self.addCleanup(p.stop)
        p = patch.dict(os.environ, {'BOTPAI_FILHO': ''})
        p.start()
        self.addCleanup(p.stop)

    def pedir(self, metodo, caminho, corpo=None, cabecalhos=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.pai.server_address[1], timeout=10)
        try:
            conn.request(metodo, caminho, body=corpo, headers=cabecalhos or {})
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()

    def test_sem_barra_redireciona(self):
        status, cab, _ = self.pedir('GET', f'/loja/{BF}?a=1')
        self.assertEqual(status, 301)
        self.assertEqual(cab['Location'], f'/loja/{BF}/?a=1')

    def test_repassa_get_com_query_e_ip(self):
        status, cab, corpo = self.pedir('GET', f'/loja/{BF}/api/config?x=1', cabecalhos={'X-Forwarded-For': '1.1.1.1, 2.2.2.2'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(corpo)['path'], '/api/config?x=1')
        self.assertEqual(cab['Cache-Control'], 'no-cache')
        pedido = _FilhoFalso.pedidos[-1]
        self.assertEqual(pedido['xff'], '2.2.2.2')
        self.assertEqual(pedido['prefixo'], f'/loja/{BF}')

    def test_raiz_da_loja(self):
        status, _, corpo = self.pedir('GET', f'/loja/{BF}/')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(corpo)['path'], '/')

    def test_repassa_post_com_corpo(self):
        dados = json.dumps({'itens': [{'nome': 'X', 'qtd': 1}], 'cupom': 'OFF10'}).encode()
        status, _, _ = self.pedir('POST', f'/loja/{BF}/api/comprar', dados, {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        pedido = _FilhoFalso.pedidos[-1]
        self.assertEqual((pedido['metodo'], pedido['path'], pedido['corpo'], pedido['tipo']),
                         ('POST', '/api/comprar', dados, 'application/json'))

    def test_checkout_e_pagar_passam(self):
        for caminho in ('/api/checkout/abc', '/pagar/abc', '/pwa/logo-96.png', '/sw.js', '/img?n=x', '/avatar/a.jpg'):
            status, _, _ = self.pedir('GET', f'/loja/{BF}{caminho}')
            self.assertEqual(status, 200, caminho)

    def test_bloqueia_painel_admin_botpai_revenda(self):
        for metodo, caminho in (('GET', '/admin'), ('GET', '/admin/'), ('GET', '/botpai'), ('GET', '/revenda'),
                                ('POST', '/api/admin/eu'), ('POST', '/api/admin'), ('POST', '/api/botpai/painel'),
                                ('POST', '/api/pix-checkout/filho'), ('POST', '/api/revenda'),
                                ('POST', '/api/revenda/produtos'), ('GET', '/api/../admin'),
                                ('GET', '//admin'), ('GET', '/x/../admin')):
            status, _, _ = self.pedir(metodo, f'/loja/{BF}{caminho}', b'{}' if metodo == 'POST' else None)
            self.assertEqual(status, 404, caminho)
        self.assertEqual(_FilhoFalso.pedidos, [])

    def test_post_grande_demais(self):
        status, _, _ = self.pedir('POST', f'/loja/{BF}/api/comprar', b'x' * 20001, {'Content-Type': 'application/json'})
        self.assertEqual(status, 413)
        self.assertEqual(_FilhoFalso.pedidos, [])

    def test_bot_desconhecido_ou_offline_da_503(self):
        status, cab, corpo = self.pedir('GET', '/loja/BF-FFFFFFFF/')
        self.assertEqual(status, 503)
        self.assertIn('text/html', cab['Content-Type'])
        self.assertIn('Loja temporariamente indispon', corpo.decode())
        self.porta = _porta_livre()   # porta sem ninguém escutando: conexão recusada
        status, _, corpo = self.pedir('GET', f'/loja/{BF}/')
        self.assertEqual(status, 503)
        self.assertNotIn(str(self.porta), corpo.decode())

    def test_porta_com_loja_de_outro_bot_da_503(self):
        _FilhoFalso.bot = 'BF-FFFF0000'   # outro filho pegou a porta depois de um reinício
        status, _, corpo = self.pedir('GET', f'/loja/{BF}/')
        self.assertEqual(status, 503)
        self.assertNotIn(b'filho', corpo)

    def test_id_invalido_nao_e_loja(self):
        with patch('whatsapp_api.handle', return_value=False):
            status, _, _ = self.pedir('GET', '/loja/bf-1234abcd/')
        self.assertEqual(status, 404)
        self.assertEqual(_FilhoFalso.pedidos, [])

    def test_location_do_filho_ganha_prefixo(self):
        status, cab, _ = self.pedir('GET', f'/loja/{BF}/api/x', cabecalhos={})
        self.assertEqual(status, 200)
        with patch.object(webapp, '_loja_caminho_ok', return_value=True):
            status, cab, _ = self.pedir('GET', f'/loja/{BF}/redireciona')
        self.assertEqual(status, 302)
        self.assertEqual(cab['Location'], f'/loja/{BF}/index.html')

    def test_no_filho_a_rota_loja_nao_existe(self):
        with patch.dict(os.environ, {'BOTPAI_FILHO': '1'}), patch('whatsapp_api.handle', return_value=False):
            status, _, _ = self.pedir('GET', f'/loja/{BF}/')
        self.assertEqual(status, 404)
        self.assertEqual(_FilhoFalso.pedidos, [])


class WebappNoFilhoTests(unittest.TestCase):
    def test_so_conexao_local_pode_anunciar_porta(self):
        for ip, encaminhado, permitido in (('127.0.0.1', '127.0.0.1', True),
                                          ('203.0.113.7', '127.0.0.1', False),
                                          ('127.0.0.1', '203.0.113.7', False)):
            h = object.__new__(webapp._H)
            dados = json.dumps({'bot_id': BF, 'loja_porta': 18555}).encode()
            h.path = '/api/botpai/filho-sync'
            h.client_address = (ip, 1234)
            h.headers = {'Content-Length': str(len(dados)), 'X-Forwarded-For': encaminhado}
            h.rfile = BytesIO(dados)
            h._resp = Mock()
            with patch('whatsapp_api.handle', return_value=False), patch.object(servidor, 'tratar') as tratar:
                h.do_POST()
            self.assertEqual('loja_porta' in tratar.call_args.args[1], permitido)

    def g(self):
        return {'api': Mock(), 'bot': Mock(), 'database': Mock(), 'entregar': Mock(),
                'gerar_pix_com_failover': Mock(), 'PixDuplicadoError': Exception,
                'check_pagamento_ja_processado': Mock()}

    def iniciar(self, env):
        srv = Mock()
        with patch.dict(os.environ, env), patch.object(webapp, 'ThreadingHTTPServer', return_value=srv) as cls, \
                patch.object(webapp, '_init_contas'), patch.object(webapp, '_blindar_bot'), \
                patch.object(webapp, '_comando_painel') as painel, \
                patch.object(webapp, '_comando_resetsenha') as reset, \
                patch.object(webapp.threading, 'Thread'):
            webapp.iniciar(self.g())
        return cls, painel, reset

    def test_filho_escuta_so_em_localhost_e_sem_comandos_do_painel(self):
        cls, painel, reset = self.iniciar({'BOTPAI_FILHO': '1', 'BOTPAI_LOJA_PORTA': '18123', 'PORT': '80'})
        cls.assert_called_once()
        self.assertEqual(cls.call_args[0][0], ('127.0.0.1', 18123))
        painel.assert_not_called()
        reset.assert_not_called()

    def test_filho_sem_porta_nao_sobe(self):
        for porta in ('', '80', '70000', 'abc'):
            cls, _, _ = self.iniciar({'BOTPAI_FILHO': '1', 'BOTPAI_LOJA_PORTA': porta})
            cls.assert_not_called()

    def test_pai_continua_em_todas_as_interfaces(self):
        cls, painel, reset = self.iniciar({'BOTPAI_FILHO': '', 'PORT': '18124'})
        self.assertEqual(cls.call_args[0][0], ('0.0.0.0', 18124))
        painel.assert_called_once()
        reset.assert_called_once()

    def test_url_publica_do_filho(self):
        with patch.dict(os.environ, {'BOTPAI_FILHO': '1', 'BOTPAI_LOJA_URL': f'https://site.test/loja/{BF}/',
                                     'WEBAPP_URL': 'https://pai.test'}):
            self.assertEqual(webapp.url_publica(), f'https://site.test/loja/{BF}/')
        with patch.dict(os.environ, {'BOTPAI_FILHO': '1', 'BOTPAI_LOJA_URL': '', 'WEBAPP_URL': 'https://pai.test'}):
            self.assertIsNone(webapp.url_publica())
        with patch.dict(os.environ, {'BOTPAI_FILHO': '', 'WEBAPP_URL': 'https://pai.test'}):
            self.assertEqual(webapp.url_publica(), 'https://pai.test')


class PortaNoFilhoSyncTests(Base):
    def test_sync_guarda_porta_e_valida(self):
        bot = self.criar()
        auth = self.filho(bot)
        self.assertIsNone(servidor.loja_porta(bot['bot_id']))
        servidor.filho_sync({**auth, 'loja_porta': 18555})
        self.assertEqual(servidor.loja_porta(bot['bot_id']), 18555)
        self.assertEqual(servidor.loja_porta(bot['bot_id'].lower()), 18555)
        for ruim in (True, 80, 70000, '1e4', 'abc', None, 18555.5):
            servidor.filho_sync({**auth, 'loja_porta': ruim})
            self.assertIsNone(servidor.loja_porta(bot['bot_id']), ruim)
        servidor.filho_sync({**auth, 'loja_porta': '18556'})
        self.assertEqual(servidor.loja_porta(bot['bot_id']), 18556)
        servidor.filho_sync(auth)   # sync sem a chave mantém a porta
        self.assertEqual(servidor.loja_porta(bot['bot_id']), 18556)

    def test_porta_velha_ou_bot_desligado_some(self):
        bot = self.criar()
        auth = self.filho(bot)
        servidor.filho_sync({**auth, 'loja_porta': 18557})
        with patch.object(servidor.time, 'time', return_value=time.time() + servidor.LOJA_VALIDA_SEGUNDOS + 5):
            self.assertIsNone(servidor.loja_porta(bot['bot_id']))
        servidor.tratar('/api/botpai/acao', {'bot_id': bot['bot_id'], 'chave': bot['chave'], 'acao': 'desligar'},
                        'ip', '', None)
        self.assertIsNone(servidor.loja_porta(bot['bot_id']))

    def test_id_invalido(self):
        for ruim in ('', 'BF-123', '../x', None):
            self.assertIsNone(servidor.loja_porta(ruim))


if __name__ == '__main__':
    unittest.main()
