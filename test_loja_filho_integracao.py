# -*- coding: utf-8 -*-
"""Integração: sobe DE VERDADE o webapp.py como Bot Pai e como bot filho (dois processos, webapp.iniciar real)
e testa o proxy /loja/<BF-ID>/ de ponta a ponta. Sem rede externa: tudo em 127.0.0.1, portas efêmeras,
pasta de trabalho temporária (database/ e settings/ reais não são tocados) e Telegram mockado."""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

REPO = os.path.dirname(os.path.abspath(__file__))
BF = 'BF-1234ABCD'

_RUNNER = textwrap.dedent(r'''
    import os, sys, json, sqlite3, threading, time
    from types import SimpleNamespace
    from unittest.mock import Mock
    import webapp

    class _DB:
        _write_lock = threading.Lock()
        def __init__(self):
            self._c = sqlite3.connect(os.path.join(os.getcwd(), 'site.db'), check_same_thread=False)
        def _connect(self):
            return self._c
        def load_user_data(self, uid):
            return None
        def __getattr__(self, nome):
            return Mock()

    if os.environ.get('BOTPAI_FILHO') != '1':
        import botpai_servidor
        botpai_servidor.DB_PATH = os.path.join(os.getcwd(), 'botpai.db')
        mapa = json.loads(os.environ['TESTE_MAPA_LOJAS'])
        botpai_servidor.loja_porta = lambda b: mapa.get(b)
    else:
        # registra cada pedido que chega ao processo filho (o proxy do Pai não repassa cabeçalhos extras)
        _log_lock = threading.Lock()
        orig_end = webapp._H.end_headers
        def end_headers(self):
            with _log_lock, open(os.path.join(os.getcwd(), 'pedidos.jsonl'), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'metodo': self.command, 'path': self.path,
                                    'xff': self.headers.get('X-Forwarded-For'),
                                    'prefixo': self.headers.get('X-Forwarded-Prefix')}) + '\n')
            return orig_end(self)
        webapp._H.end_headers = end_headers

    g = {'api': Mock(), 'bot': Mock(), 'database': _DB(), 'entregar': Mock(),
         'gerar_pix_com_failover': Mock(), 'PixDuplicadoError': type('PixDup', (Exception,), {}),
         'check_pagamento_ja_processado': Mock(return_value=False)}
    webapp.iniciar(g)
    print('PRONTO', flush=True)
    while True:
        time.sleep(3600)
''')


def _porta_livre():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _esperar(porta, proc, segundos=30):
    fim = time.time() + segundos
    while time.time() < fim:
        if proc.poll() is not None:
            raise RuntimeError(f'processo saiu: {proc.stdout.read().decode(errors="replace")}')
        try:
            with socket.create_connection(('127.0.0.1', porta), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f'porta {porta} não abriu')


def _ips_externos():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if not info[4][0].startswith('127.'):
                ips.add(info[4][0])
    except OSError:
        pass
    return ips


class LojaFilhoIntegracao(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.procs = []
        runner = os.path.join(cls.tmp.name, '_runner_loja.py')
        with open(runner, 'w', encoding='utf-8') as f:
            f.write(_RUNNER)
        cls.porta_filho = _porta_livre()
        cls.porta_pai = _porta_livre()
        base_env = {k: v for k, v in os.environ.items()
                    if k not in ('BOTPAI_FILHO', 'BOTPAI_LOJA_PORTA', 'BOTPAI_LOJA_URL', 'PORT', 'WEBAPP_URL')}
        base_env['PYTHONPATH'] = REPO
        base_env['PYTHONIOENCODING'] = 'utf-8'
        for nome, extra in (('filho', {'BOTPAI_FILHO': '1', 'BOTPAI_LOJA_PORTA': str(cls.porta_filho),
                                       'BOTPAI_LOJA_URL': f'https://pai.test/loja/{BF}/', 'PORT': str(cls.porta_pai)}),
                            ('pai', {'PORT': str(cls.porta_pai),
                                     'TESTE_MAPA_LOJAS': json.dumps({BF: cls.porta_filho})})):
            pasta = os.path.join(cls.tmp.name, nome)
            os.makedirs(pasta)
            proc = subprocess.Popen([sys.executable, runner], cwd=pasta, env={**base_env, **extra},
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            cls.procs.append(proc)
            _esperar(cls.porta_filho if nome == 'filho' else cls.porta_pai, proc)

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            p.kill()
            p.wait(10)
            p.stdout.close()
        cls.tmp.cleanup()

    def _log_filho(self):
        try:
            with open(os.path.join(self.tmp.name, 'filho', 'pedidos.jsonl'), encoding='utf-8') as f:
                return [json.loads(x) for x in f if x.strip()]
        except FileNotFoundError:
            return []

    def pedir(self, metodo, caminho, porta=None, corpo=None, cab=None):
        """Como _pedir, e marca na resposta (cabeçalhos x-teste-*) se o pedido chegou ao processo filho."""
        antes = len(self._log_filho())
        st, cab_r, dados = self._pedir(metodo, caminho, porta, corpo, cab)
        novos = self._log_filho()[antes:]
        if novos:
            cab_r['x-teste-processo'] = 'filho'
            cab_r['x-teste-recebeu-path'] = novos[-1]['path']
            cab_r['x-teste-recebeu-xff'] = novos[-1]['xff'] or ''
            cab_r['x-teste-recebeu-prefixo'] = novos[-1]['prefixo'] or ''
        return st, cab_r, dados

    def _pedir(self, metodo, caminho, porta=None, corpo=None, cab=None):
        conn = http.client.HTTPConnection('127.0.0.1', porta or self.porta_pai, timeout=15)
        try:
            conn.putrequest(metodo, caminho, skip_accept_encoding=True)   # sem normalizar o caminho
            for k, v in (cab or {}).items():
                conn.putheader(k, v)
            if corpo is not None:
                conn.putheader('Content-Length', str(len(corpo)))
            conn.endheaders(corpo)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    # ---------------------------------------------------------------- caminho feliz
    def test_index_vem_do_filho(self):
        st, cab, corpo = self.pedir('GET', f'/loja/{BF}/')
        self.assertEqual(st, 200)
        self.assertEqual(cab.get('x-teste-processo'), 'filho')
        self.assertIn('text/html', cab['content-type'])
        with open(os.path.join(REPO, 'webapp_static', 'index.html'), 'rb') as f:
            original = f.read()
        self.assertIn(b'<html', corpo.lower())
        self.assertNotIn(b'__RL_VERSAO__', corpo)
        self.assertEqual(len(corpo.splitlines()), len(original.splitlines()))
        st2, _, corpo2 = self.pedir('GET', f'/loja/{BF}/index.html')
        self.assertEqual((st2, corpo2), (200, corpo))

    def test_api_chega_ao_filho_com_xff(self):
        st, cab, corpo = self.pedir('GET', f'/loja/{BF}/api/config?x=1')
        self.assertEqual(st, 200)
        self.assertEqual(cab.get('x-teste-processo'), 'filho')
        self.assertEqual(cab.get('x-teste-recebeu-path'), '/api/config?x=1')
        self.assertEqual(cab.get('x-teste-recebeu-xff'), '127.0.0.1')
        self.assertEqual(cab.get('x-teste-recebeu-prefixo'), f'/loja/{BF}')
        self.assertIn('google', json.loads(corpo))
        _, cab, _ = self.pedir('GET', f'/loja/{BF}/api/config', cab={'X-Forwarded-For': '6.6.6.6, 203.0.113.9'})
        self.assertEqual(cab.get('x-teste-recebeu-xff'), '203.0.113.9')

    def test_post_api_chega_ao_filho(self):
        st, cab, corpo = self.pedir('POST', f'/loja/{BF}/api/loja', corpo=b'{}',
                                    cab={'Content-Type': 'application/json'})
        self.assertEqual(cab.get('x-teste-processo'), 'filho')
        self.assertEqual(st, 401)   # sem sessão: a própria loja do filho responde
        self.assertIn('erro', json.loads(corpo))

    def test_estaticos_da_loja(self):
        for caminho in ('/versao.json', '/sw.js', '/manifest.webmanifest'):
            st, cab, _ = self.pedir('GET', f'/loja/{BF}{caminho}')
            self.assertEqual((st, cab.get('x-teste-processo')), (200, 'filho'), caminho)

    def test_sem_barra_redireciona(self):
        st, cab, _ = self.pedir('GET', f'/loja/{BF}')
        self.assertEqual((st, cab['location']), (301, f'/loja/{BF}/'))

    # ---------------------------------------------------------------- bloqueios
    def test_admin_botpai_revenda_bloqueados(self):
        casos = [('GET', '/admin'), ('GET', '/admin/'), ('GET', '/botpai'), ('GET', '/botpai/'),
                 ('GET', '/revenda'), ('POST', '/api/admin/x'), ('POST', '/api/admin'),
                 ('POST', '/api/admin/entrar_link'), ('POST', '/api/botpai/painel'),
                 ('POST', '/api/botpai/filho-sync'), ('POST', '/api/pix-checkout/filho'), ('POST', '/api/revenda'), ('POST', '/api/revenda/pedir'),
                 ('GET', '/health')]
        for metodo, caminho in casos:
            st, cab, corpo = self.pedir(metodo, f'/loja/{BF}{caminho}', corpo=b'{}' if metodo == 'POST' else None,
                                        cab={'Content-Type': 'application/json'})
            self.assertEqual(st, 404, caminho)
            self.assertNotIn('x-teste-processo', cab, caminho)
            self.assertNotIn(b'<html', corpo.lower(), caminho)

    def test_traversal_nao_escapa(self):
        for caminho in ('/../admin', '/api/../admin', '/api/../api/admin/x', '/%2e%2e/admin', '/api/%2e%2e/admin',
                        '/api/%2E%2E/botpai/painel', '//admin', '/api//admin/x', '/.%2e/admin', '/api\\..\\admin',
                        '/./admin', '/api/./admin/x'):
            for metodo in ('GET', 'POST'):
                st, cab, corpo = self.pedir(metodo, f'/loja/{BF}{caminho}',
                                            corpo=b'{}' if metodo == 'POST' else None,
                                            cab={'Content-Type': 'application/json'})
                if 'x-teste-processo' in cab:
                    # chegou ao filho: só pode ter sido tratado como rota desconhecida/sem sessão, nunca admin
                    self.assertIn(st, (401, 404), (metodo, caminho, st, corpo[:200]))
                    self.assertNotIn(b'Acesso restrito', corpo)
                    self.assertNotIn(b'<html', corpo.lower(), (metodo, caminho))
                else:
                    self.assertEqual(st, 404, (metodo, caminho))
        # o Pai também não troca de loja por traversal
        st, cab, _ = self.pedir('GET', f'/loja/{BF}/../BF-FFFFFFFF/')
        self.assertEqual(st, 404)
        self.assertNotIn('x-teste-processo', cab)

    def test_id_invalido_ou_desconhecido(self):
        for caminho in ('/loja/bf-1234abcd/', '/loja/BF-123/', '/loja/BF-1234ABCDE/', '/loja/../admin',
                        '/loja/BF-GGGGGGGG/'):
            st, cab, corpo = self.pedir('GET', caminho)
            self.assertEqual(st, 404, caminho)
            self.assertNotIn('x-teste-processo', cab)
        st, cab, corpo = self.pedir('GET', '/loja/BF-FFFFFFFF/')
        self.assertEqual(st, 503)
        texto = corpo.decode('utf-8')
        self.assertIn('indispon', texto)
        for vazamento in (str(self.porta_filho), '127.0.0.1', 'Traceback', 'BF-FFFFFFFF'):
            self.assertNotIn(vazamento, texto)

    # ---------------------------------------------------------------- isolamento
    def test_filho_so_em_localhost(self):
        st, _, _ = self.pedir('GET', '/versao.json', porta=self.porta_filho)
        self.assertEqual(st, 200)
        for ip in _ips_externos():
            with self.assertRaises(OSError, msg=ip):
                socket.create_connection((ip, self.porta_filho), timeout=2).close()
        # o filho não sobe na PORT do Pai (ela está com o Pai)
        st, cab, _ = self.pedir('GET', '/health')
        self.assertNotIn('x-teste-processo', cab)

    def test_rotas_do_pai_continuam(self):
        st, cab, corpo = self.pedir('GET', '/')
        self.assertEqual(st, 200)
        self.assertNotIn('x-teste-processo', cab)
        _, _, filho = self.pedir('GET', '/', porta=self.porta_filho)
        self.assertEqual(corpo, filho)   # mesmo index.html, sem reescrita
        for caminho, esperado in (('/health', 200), ('/versao.json', 200), ('/admin', 200), ('/botpai', 200),
                                  ('/revenda', 200), ('/sw.js', 200), ('/manifest.webmanifest', 200),
                                  ('/api/config', 200), ('/nao-existe', 404), ('/loja', 404), ('/loja/', 404)):
            st, cab, _ = self.pedir('GET', caminho)
            self.assertEqual(st, esperado, caminho)
            self.assertNotIn('x-teste-processo', cab, caminho)


if __name__ == '__main__':
    unittest.main()
