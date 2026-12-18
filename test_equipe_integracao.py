# -*- coding: utf-8 -*-
"""Integração HTTP da "Equipe com permissões": sobe o servidor real do webapp (webapp.iniciar + _H) num
cwd temporário, com bot/api falsos e banco SQLite temporário (nunca toca no database/ real), e confere
por HTTP quem passa e quem leva 403 em cada rota /api/admin/*."""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

import webapp

DONO = 1000
CLIENTE = 3001
SO_TICKETS = 2001
SO_SAC = 2002
CORINGA = 2003      # membro que vai recebendo uma permissão de cada vez

MSG_NEGADO = ('Você não tem permissão para esta área do painel. Peça ao ADM para liberar.',
              'Acesso restrito a administradores.')

# rotas que rodam de verdade (sem efeito fora do cwd/banco temporários); o resto vira stub depois da autorização
REAIS = {'eu', 'equipe/listar', 'equipe/salvar', 'equipe/remover', 'tickets/listar', 'tickets/ver',
         'tickets/responder', 'tickets/fechar', 'config/ver', 'eventos/estado'}

SENSIVEIS = ['admins/listar', 'admins/adicionar', 'admins/remover', 'equipe/listar', 'equipe/salvar',
             'equipe/remover', 'botpai/listar', 'botpai/gerar', 'botpai/revogar', 'pagamentos/credenciais',
             'backup/estado', 'backup/acao', 'integracao_estoque/salvar', 'integracao_estoque/desconectar',
             'rota/inventada', 'eu/../admins/listar']


class FakeBot:
    def __init__(self):
        self.handlers = []
        self.enviadas = []

    def message_handler(self, **kw):
        def deco(f):
            self.handlers.append((kw, f))
            return f
        return deco

    def callback_query_handler(self, **kw):
        return self.message_handler(**kw)

    def send_message(self, chat_id, text=None, **k):
        self.enviadas.append((int(chat_id), text))
        return SimpleNamespace(message_id=len(self.enviadas))

    def reply_to(self, m, text, **k):
        return self.send_message(m.chat.id, text)

    def get_chat(self, uid):
        return SimpleNamespace(first_name=f'Pessoa{uid}', username=None)

    def __getattr__(self, nome):
        if nome.startswith('_'):
            raise AttributeError(nome)
        return lambda *a, **k: None


class FakeDB:
    def __init__(self, path):
        self.path = path
        self._write_lock = threading.RLock()
        self._local = threading.local()
        self._todas = []
        self.users = {}
        con = self._connect()
        con.executescript('''
            CREATE TABLE users (user_id INTEGER PRIMARY KEY, username TEXT, banned TEXT DEFAULT 'False', saldo REAL DEFAULT 0);
            CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, numero TEXT, user_id INTEGER, nome TEXT,
                username TEXT, categoria TEXT, status TEXT, criado_em TEXT, atualizado_em TEXT);
            CREATE TABLE ticket_mensagens (id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, remetente TEXT,
                autor_nome TEXT, tipo TEXT, conteudo TEXT, criado_em TEXT, data TEXT);
        ''')
        con.commit()

    def _connect(self):
        con = getattr(self._local, 'con', None)
        if con is None:
            con = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            con.row_factory = sqlite3.Row
            self._local.con = con
            self._todas.append(con)
        return con

    def fechar(self):
        for c in self._todas:
            c.close()

    def load_user_data(self, uid):
        return self.users.get(int(uid))

    def initialize_user(self, uid, username=None):
        self.users[int(uid)] = {'id': int(uid), 'username': username, 'nome': f'Pessoa{uid}'}
        con = self._connect()
        con.execute('INSERT OR IGNORE INTO users (user_id, username) VALUES (?,?)', (int(uid), username))
        con.commit()


def _api():
    return SimpleNamespace(
        Admin=SimpleNamespace(verificar_admin=lambda i: False),
        CredentialsChange=SimpleNamespace(id_dono=lambda: DONO, token_bot=lambda: '123456:SEGREDO-DE-TESTE'),
        InfoUser=SimpleNamespace(verificar_ban=lambda i: False, saldo=lambda i: 0.0),
    )


class _Servidor(unittest.TestCase):
    """Sobe UM servidor por classe via webapp.iniciar (o mesmo caminho do bot.py)."""

    @classmethod
    def setUpClass(cls):
        cls.cwd_antigo = os.getcwd()
        cls.tmp = tempfile.mkdtemp(prefix='equipe_int_')
        os.chdir(cls.tmp)
        os.makedirs('settings')
        os.makedirs('database')
        with open('settings/webapp.json', 'w', encoding='utf-8') as f:
            json.dump({'url': 'https://loja.teste', 'admin_emails': ['segredo@adm.com']}, f)
        cls.G_antigo = dict(webapp.G)
        cls.bot = FakeBot()
        cls.db = FakeDB(os.path.join(cls.tmp, 'teste.db'))
        cls.api = _api()
        for uid in (DONO, CLIENTE, SO_TICKETS, SO_SAC, CORINGA):
            cls.db.initialize_user(uid, f'user{uid}')
        cls.patches = [
            patch.dict(sys.modules, {'central': cls.api}),       # equipe._eh_admin_bot usa "import central"
            patch.dict(os.environ, {'BOTPAI_FILHO': '', 'WEBAPP_URL': '', 'PORT': ''}),
            patch('whatsapp_api.handle', return_value=False),
        ]
        for p in cls.patches:
            p.start()
        servidores = []

        class _Srv(webapp.ThreadingHTTPServer):
            def __init__(self, addr, h):
                super().__init__(('127.0.0.1', 0), h)     # nunca expõe em 0.0.0.0 / porta fixa
                servidores.append(self)

        g = {'api': cls.api, 'bot': cls.bot, 'database': cls.db, 'entregar': lambda *a, **k: None,
             'gerar_pix_com_failover': lambda *a, **k: None, 'PixDuplicadoError': Exception,
             'check_pagamento_ja_processado': lambda *a, **k: False,
             'is_admin_user': lambda uid: int(uid) == DONO}
        with patch.object(webapp, 'ThreadingHTTPServer', _Srv):
            webapp.iniciar(g)
        cls.srv = servidores[0]
        cls.base = f'http://127.0.0.1:{cls.srv.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        for p in reversed(cls.patches):
            p.stop()
        webapp.G.clear()
        webapp.G.update(cls.G_antigo)
        cls.db.fechar()
        os.chdir(cls.cwd_antigo)
        shutil.rmtree(cls.tmp, True)

    def setUp(self):
        webapp._hist_ip.clear()
        webapp._pedidos_ip.clear()
        webapp._codigos.clear()

    # ---------------------------------------------------------------- http
    def post(self, rota, corpo=None):
        dados = json.dumps(corpo or {}).encode()
        req = urllib.request.Request(self.base + rota, data=dados, method='POST',
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b'{}')
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')

    def adm(self, token, r, **dados):
        return self.post('/api/admin/' + r, {'token': token, **dados})

    def entrar_link(self, uid):
        link = webapp.link_painel_admin(uid)
        self.assertIn('#k=', link)
        return self.post('/api/admin/entrar_link', {'chave': link.split('#k=', 1)[1]}), link

    def token_link(self, uid):
        (st, js), _ = self.entrar_link(uid)
        self.assertEqual(st, 200, js)
        return js['token']

    def codigo_enviado(self, uid):
        for cid, txt in reversed(self.bot.enviadas):
            if cid == uid and txt and 'Código de acesso' in txt:
                return re.search(r'<code>(\d{6})</code>', txt).group(1)
        return None


class EquipePermissoesHttpTests(_Servidor):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import admin_painel
        cls.ap = admin_painel
        real = admin_painel.tratar

        def tratar(G, cfg, wb, rota, d, u):
            r = rota[len('/api/admin/'):]
            if r in REAIS:
                return real(G, cfg, wb, rota, d, u)
            return {'_stub': r, 'papel': getattr(u, 'papel', None)}

        estado_eventos = {'natal': {'x': 1}, 'caixa': {'x': 2}, 'sac': {'x': 3}, 'geral': 1}
        cls.patches2 = [patch.object(admin_painel, 'tratar', side_effect=tratar),
                        patch.object(admin_painel, '_eventos_estado', return_value=estado_eventos),
                        patch('revenda.solicitacoes', return_value=[]),
                        patch('revenda.atualizar_solicitacao', return_value={'ok': True})]
        for p in cls.patches2:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls.patches2):
            p.stop()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.t_adm = self.token_link(DONO)
        for uid, perms in ((SO_TICKETS, ['tickets']), (SO_SAC, ['sac']), (CORINGA, [])):
            st, js = self.adm(self.t_adm, 'equipe/salvar', id=uid, nome=f'Membro {uid}', permissoes=perms)
            self.assertEqual(st, 200, js)
        webapp._hist_ip.clear()
        self.t_tickets = self.token_link(SO_TICKETS)
        self.t_sac = self.token_link(SO_SAC)
        self.t_coringa = self.token_link(CORINGA)
        webapp._hist_ip.clear()
        self.bot.enviadas.clear()
        self.t_cliente = self._login_codigo(CLIENTE)

    def tearDown(self):
        for uid in (SO_TICKETS, SO_SAC, CORINGA):
            self.adm(self.t_adm, 'equipe/remover', id=uid)

    def _login_codigo(self, uid, painel=False):
        st, js = self.post('/api/login/codigo', {'telegram': str(uid), 'painel': painel})
        self.assertEqual(st, 200, js)
        cod = self.codigo_enviado(uid)
        self.assertIsNotNone(cod, 'o bot não mandou o código')
        st, js = self.post('/api/login/entrar', {'telegram': str(uid), 'codigo': cod})
        self.assertEqual(st, 200, js)
        return js['token']

    def negado(self, st, js, ctx):
        self.assertEqual(st, 403, f'{ctx}: {st} {js}')
        self.assertIn(js.get('erro'), MSG_NEGADO, ctx)

    def passou(self, st, js, r, ctx):
        if r in REAIS:
            self.assertNotEqual(st, 403, f'{ctx}: {st} {js}')
            self.assertNotIn(js.get('erro'), MSG_NEGADO, ctx)
        else:
            self.assertEqual(st, 200, f'{ctx}: {st} {js}')

    def _payload(self, r):
        if r == 'tickets/ver':
            return {'id': 999}
        return {}

    # ------------------------------------------------------------------ testes
    def test_cada_rota_do_mapa_por_permissao(self):
        import equipe
        rotas = list(self.ap.ROTAS_PERMISSAO)
        for chave in equipe.CHAVES:
            st, js = self.adm(self.t_adm, 'equipe/salvar', id=CORINGA, permissoes=[chave])
            self.assertEqual(st, 200, js)
            for r in rotas:
                rota_real = 'revenda' if r == 'revenda' else r
                st, js = self.adm(self.t_coringa, rota_real, **self._payload(r))
                ctx = f'perm={chave} rota={r}'
                if chave in self.ap.ROTAS_PERMISSAO[r]:
                    self.passou(st, js, r, ctx)
                else:
                    self.negado(st, js, ctx)

    def test_membros_so_tickets_e_so_sac(self):
        for token, perm in ((self.t_tickets, 'tickets'), (self.t_sac, 'sac')):
            for r, perms in self.ap.ROTAS_PERMISSAO.items():
                st, js = self.adm(token, r, **self._payload(r))
                if perm in perms:
                    self.passou(st, js, r, f'{perm} {r}')
                else:
                    self.negado(st, js, f'{perm} {r}')
            st, js = self.adm(token, 'eu')
            self.assertEqual(st, 200, js)
            self.assertEqual((js['papel'], js['permissoes']), ('equipe', [perm]))

    def test_rotas_sensiveis(self):
        import equipe
        st, js = self.adm(self.t_adm, 'equipe/salvar', id=CORINGA, permissoes=list(equipe.CHAVES))
        self.assertEqual(st, 200, js)
        for token, nome in ((self.t_tickets, 'tickets'), (self.t_sac, 'sac'), (self.t_coringa, 'todas-perms')):
            for r in SENSIVEIS:
                st, js = self.adm(token, r)
                self.negado(st, js, f'{nome} {r}')
        # clientes/saldo e transmitir só com a permissão certa
        for r, perm in (('clientes/saldo', 'clientes'), ('transmitir', 'config'), ('revenda', 'revenda'),
                        ('revenda/status', 'revenda')):
            for token in (self.t_tickets, self.t_sac):
                self.negado(*self.adm(token, r), r)
            self.passou(*self.adm(self.t_coringa, r), r, f'todas {r}')
        # /api/admin/revenda direto
        self.negado(*self.post('/api/admin/revenda', {'token': self.t_sac}), 'revenda sac')

    def test_eventos_acao_por_area(self):
        casos = [({'acao': 'natal_ligar'}, False), ({'acao': 'premio_x'}, False), ({'acao': 'caixa_enviar'}, False),
                 ({'acao': 'config', 'dados': {'natal_on': True}}, False),
                 ({'acao': 'config', 'dados': {'sac_on': True, 'natal_on': True}}, False),
                 ({'acao': 'config', 'dados': {}}, False), ({'acao': 'config'}, False),
                 ({'acao': 'apagar_tudo'}, False), ({}, False), ({'acao': ['sac_responder']}, False),
                 ({'acao': 'sac_responder', 'id': 1}, True), ({'acao': 'sac_status'}, True),
                 ({'acao': 'config', 'dados': {'sac_ativo': True}}, True)]
        for corpo, ok in casos:
            st, js = self.adm(self.t_sac, 'eventos/acao', **corpo)
            if ok:
                self.passou(st, js, 'eventos/acao', f'sac {corpo}')
            else:
                self.negado(st, js, f'sac {corpo}')
            self.negado(*self.adm(self.t_tickets, 'eventos/acao', **corpo), f'tickets {corpo}')
            self.assertEqual(self.adm(self.t_adm, 'eventos/acao', **corpo)[0], 200, corpo)
        # quem só tem natal
        st, js = self.adm(self.t_adm, 'equipe/salvar', id=CORINGA, permissoes=['natal'])
        self.assertEqual(st, 200)
        self.assertEqual(self.adm(self.t_coringa, 'eventos/acao', acao='natal_ligar')[0], 200)
        self.negado(*self.adm(self.t_coringa, 'eventos/acao', acao='sac_responder'), 'natal->sac')

    def test_eventos_estado_filtrado(self):
        st, js = self.adm(self.t_sac, 'eventos/estado')
        self.assertEqual(st, 200, js)
        self.assertEqual(set(js), {'sac', 'geral'})
        st, js = self.adm(self.t_adm, 'eventos/estado')
        self.assertEqual(set(js), {'natal', 'caixa', 'sac', 'geral'})
        self.negado(*self.adm(self.t_tickets, 'eventos/estado'), 'tickets eventos/estado')

    def test_config_ver_esconde_emails_da_equipe(self):
        self.adm(self.t_adm, 'equipe/salvar', id=CORINGA, permissoes=['config'])
        st, js = self.adm(self.t_coringa, 'config/ver')
        self.assertEqual(st, 200, js)
        self.assertEqual(js['admin_emails'], [])
        st, js = self.adm(self.t_adm, 'config/ver')
        self.assertEqual(js['admin_emails'], ['segredo@adm.com'])

    def test_admin_completo_tem_tudo(self):
        st, js = self.adm(self.t_adm, 'eu')
        self.assertEqual((st, js['papel']), (200, 'admin'))
        for r in list(self.ap.ROTAS_PERMISSAO) + SENSIVEIS:
            if r in REAIS:
                continue
            st, js = self.adm(self.t_adm, r)
            self.assertEqual(st, 200, f'{r}: {js}')
            if not r.startswith('revenda'):          # /api/admin/revenda* é respondido pelo webapp
                self.assertEqual(js.get('papel'), 'admin', r)
        st, js = self.adm(self.t_adm, 'equipe/listar')
        self.assertEqual(st, 200)
        self.assertEqual({m['id'] for m in js['itens']}, {SO_TICKETS, SO_SAC, CORINGA})

    def test_cliente_comum_403_em_tudo(self):
        for r in ['eu'] + list(self.ap.ROTAS_PERMISSAO) + SENSIVEIS + ['eventos/acao']:
            st, js = self.adm(self.t_cliente, r, acao='sac_responder')
            self.negado(st, js, f'cliente {r}')
        # cliente comum não recebe código pela tela do painel (resposta igual, sem mensagem)
        self.bot.enviadas.clear()
        webapp._codigos.clear()
        st, js = self.post('/api/login/codigo', {'telegram': str(CLIENTE), 'painel': True})
        self.assertEqual((st, js), (200, {'ok': True}))
        self.assertIsNone(self.codigo_enviado(CLIENTE))

    def test_ticket_responder_e_fechar_de_verdade(self):
        con = self.db._connect()
        tid = con.execute("INSERT INTO tickets (numero, user_id, nome, status) VALUES ('#T1', ?, 'Cli', 'aberto')",
                          (CLIENTE,)).lastrowid
        con.commit()
        self.negado(*self.adm(self.t_sac, 'tickets/responder', id=tid, mensagem='oi'), 'sac responder')
        self.bot.enviadas.clear()
        st, js = self.adm(self.t_tickets, 'tickets/responder', id=tid, mensagem='Olá <b>x</b>')
        self.assertEqual(st, 200, js)
        self.assertEqual(js['mensagens'][-1]['remetente'], 'atendente')
        self.assertEqual(js['mensagens'][-1]['autor_nome'], f'Membro {SO_TICKETS}')
        self.assertEqual(self.bot.enviadas[-1][0], CLIENTE)
        self.assertIn('&lt;b&gt;x&lt;/b&gt;', self.bot.enviadas[-1][1])
        st, js = self.adm(self.t_tickets, 'tickets/fechar', id=tid)
        self.assertEqual((st, js['ticket']['status']), (200, 'fechado'))
        self.assertEqual(self.adm(self.t_tickets, 'tickets/responder', id=tid, mensagem='oi')[0], 409)

    def test_remover_derruba_sessao_e_link(self):
        (st, _), link = self.entrar_link(SO_SAC)
        self.assertEqual(st, 200)
        self.assertEqual(self.adm(self.t_sac, 'eventos/estado')[0], 200)
        st, js = self.adm(self.t_adm, 'equipe/remover', id=SO_SAC)
        self.assertEqual(st, 200, js)
        st, js = self.adm(self.t_sac, 'eventos/estado')
        self.assertIn(st, (401, 403), js)
        self.estado_pos_remocao = st
        webapp._hist_ip.clear()
        st, js = self.post('/api/admin/entrar_link', {'chave': link.split('#k=', 1)[1]})
        self.assertEqual(st, 401, js)
        # cadastrar de novo não ressuscita o link antigo
        self.adm(self.t_adm, 'equipe/salvar', id=SO_SAC, nome='Volta', permissoes=['sac'])
        st, js = self.post('/api/admin/entrar_link', {'chave': link.split('#k=', 1)[1]})
        self.assertEqual(st, 401, js)

    def test_remover_pelo_modulo_sessao_aberta_leva_403(self):
        """Remoção feita fora da rota (ex.: equipe.remover sem revogar): a sessão aberta tem que perder o acesso."""
        import equipe
        self.assertEqual(self.adm(self.t_tickets, 'tickets/listar')[0], 200)
        self.assertTrue(equipe.remover(SO_TICKETS))
        self.negado(*self.adm(self.t_tickets, 'tickets/listar'), 'apos equipe.remover')
        self.negado(*self.adm(self.t_tickets, 'eu'), 'eu apos equipe.remover')

    def test_membro_entra_por_codigo_do_painel_mesmo_em_manutencao(self):
        with open('settings/maintenance.json', 'w', encoding='utf-8') as f:
            json.dump({'on': True, 'enabled': True, 'ativo': True}, f)
        try:
            import rl_maintenance
            em_manut = rl_maintenance.is_on()
            token = self._login_codigo(SO_SAC, painel=True)
            st, js = self.adm(token, 'eu')
            self.assertEqual((st, js['papel'], js['permissoes']), (200, 'equipe', ['sac']))
            if em_manut:
                webapp._codigos.clear()
                st, js = self.post('/api/login/codigo', {'telegram': str(CLIENTE)})
                self.assertEqual(st, 503, js)
        finally:
            os.remove('settings/maintenance.json')

    def test_comando_painel_do_membro(self):
        h = [f for kw, f in self.bot.handlers if 'painel' in (kw.get('commands') or [])]
        self.assertEqual(len(h), 1)
        msg = lambda uid, tipo: SimpleNamespace(from_user=SimpleNamespace(id=uid), text='/painel',
                                                chat=SimpleNamespace(id=uid, type=tipo))
        self.bot.enviadas.clear()
        h[0](msg(SO_SAC, 'group'))
        h[0](msg(CLIENTE, 'private'))
        self.assertEqual(self.bot.enviadas, [])
        h[0](msg(SO_SAC, 'private'))
        self.assertEqual(len(self.bot.enviadas), 1)
        texto = self.bot.enviadas[0][1]
        self.assertIn('Painel da equipe', texto)
        chave = re.search(r'#k=(\S+)', texto).group(1)
        st, js = self.post('/api/admin/entrar_link', {'chave': chave})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.adm(js['token'], 'eu')[1]['papel'], 'equipe')


class LoginClienteLojaHttpTests(_Servidor):
    """Login por código do cliente na loja (deve se comportar igual ao HEAD; não depende do equipe.py)."""

    def test_login_por_codigo_cliente(self):
        self.bot.enviadas.clear()
        st, js = self.post('/api/login/codigo', {'telegram': str(CLIENTE)})
        self.assertEqual((st, js), (200, {'ok': True}))
        self.assertEqual(len([e for e in self.bot.enviadas if e[0] == CLIENTE]), 1)
        cod = self.codigo_enviado(CLIENTE)
        st, js = self.post('/api/login/codigo', {'telegram': str(CLIENTE)})
        self.assertEqual(st, 429, js)
        errado = '000000' if cod != '000000' else '111111'
        st, js = self.post('/api/login/entrar', {'telegram': str(CLIENTE), 'codigo': errado})
        self.assertEqual(st, 400, js)
        st, js = self.post('/api/login/entrar', {'telegram': str(CLIENTE), 'codigo': cod})
        self.assertEqual(st, 200, js)
        token = js['token']
        st, js = self.post('/api/admin/eu', {'token': token})
        self.assertEqual(st, 403, js)
        st, js = self.post('/api/login/entrar', {'telegram': str(CLIENTE), 'codigo': cod})
        self.assertEqual(st, 400, js)            # código é de uso único
        st, js = self.post('/api/login/codigo', {'telegram': '999999'})
        self.assertEqual(st, 404, js)
        st, js = self.post('/api/logout', {'token': token})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.post('/api/admin/eu', {'token': token})[0], 401)


if __name__ == '__main__':
    unittest.main()
