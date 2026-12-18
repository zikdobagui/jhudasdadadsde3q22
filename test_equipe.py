# -*- coding: utf-8 -*-
"""Equipe com permissões: dados (equipe.py), mapa rota→permissão (admin_painel), login por chave e resposta de ticket."""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import admin_painel
import equipe
import webapp

MEMBRO = 555
ADMIN = 42


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = patch.object(equipe, 'ARQ', os.path.join(self.tmp, 'database', 'equipe.json'))
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(equipe, '_eh_admin_bot', side_effect=lambda uid: int(uid) == ADMIN)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(admin_painel, '_registrar')
        self.registrar = p.start()
        self.addCleanup(p.stop)


class EquipeDadosTests(_Base):
    def test_salvar_listar_obter_remover(self):
        self.assertEqual(equipe.listar(), [])
        self.assertIsNone(equipe.permissoes(MEMBRO))
        m = equipe.salvar(MEMBRO, 'Maria', ['sac', 'tickets', 'sac'])
        self.assertEqual(m['permissoes'], ['tickets', 'sac'])      # sem repetição, na ordem da lista
        self.assertEqual(equipe.permissoes(MEMBRO), {'tickets', 'sac'})
        self.assertEqual(equipe.obter(MEMBRO)['nome'], 'Maria')
        self.assertEqual([x['id'] for x in equipe.listar()], [MEMBRO])
        equipe.salvar(MEMBRO, None, ['estoque'])                   # nome None mantém o atual
        self.assertEqual(equipe.obter(MEMBRO)['nome'], 'Maria')
        self.assertEqual(equipe.permissoes(MEMBRO), {'estoque'})
        with open(equipe.ARQ, encoding='utf-8') as f:
            self.assertIn(str(MEMBRO), json.load(f)['membros'])
        self.assertTrue(equipe.remover(MEMBRO))
        self.assertFalse(equipe.remover(MEMBRO))
        self.assertIsNone(equipe.permissoes(MEMBRO))

    def test_validacoes(self):
        for ruim in ('abc', '0', '-5', '', None, 10 ** 13, '12.5'):
            with self.assertRaises(equipe.ErroEquipe):
                equipe.salvar(ruim, 'x', [])
        for chave in ('admins', 'equipe', 'botpai', 'qualquer'):
            with self.assertRaises(equipe.ErroEquipe):
                equipe.salvar(MEMBRO, 'x', [chave])
        with self.assertRaises(equipe.ErroEquipe):
            equipe.salvar(MEMBRO, 'x', 'tickets')                  # precisa ser lista
        with self.assertRaises(equipe.ErroEquipe):
            equipe.salvar(ADMIN, 'Admin', ['tickets'])             # admin/dono não entra na equipe
        self.assertFalse(os.path.exists(equipe.ARQ))               # nada gravado nas recusas

    def test_alternar(self):
        equipe.salvar(MEMBRO, 'M', [])
        self.assertEqual(equipe.alternar(MEMBRO, 'sac')['permissoes'], ['sac'])
        self.assertEqual(equipe.alternar(MEMBRO, 'sac')['permissoes'], [])
        with self.assertRaises(equipe.ErroEquipe):
            equipe.alternar(999, 'sac')

    def test_chaves_nunca_delegaveis_fora_da_lista(self):
        for k in equipe.NUNCA:
            self.assertNotIn(k, equipe.CHAVES)

    def test_arquivo_corrompido_vira_vazio(self):
        os.makedirs(os.path.dirname(equipe.ARQ), exist_ok=True)
        with open(equipe.ARQ, 'w', encoding='utf-8') as f:
            f.write('{quebrado')
        self.assertEqual(equipe.listar(), [])
        self.assertIsNone(equipe.permissoes(MEMBRO))
        with self.assertRaises(equipe.ErroEquipe):                  # não sobrescreve o arquivo estragado
            equipe.salvar(MEMBRO, 'x', ['sac'])
        with open(equipe.ARQ, encoding='utf-8') as f:
            self.assertEqual(f.read(), '{quebrado')


class PermissoesTests(_Base):
    def setUp(self):
        super().setUp()
        p = patch.object(admin_painel, 'eh_admin', side_effect=lambda G, cfg, u: int(u.id) == ADMIN)
        p.start()
        self.addCleanup(p.stop)
        equipe.salvar(MEMBRO, 'Suporte', ['tickets'])

    def autorizar(self, uid, rota, d=None):
        u = SimpleNamespace(id=uid, nome='X')
        return admin_painel.autorizar({}, {}, u, '/api/admin/' + rota, d or {}), u

    def negado(self, uid, rota, d=None):
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            self.autorizar(uid, rota, d)
        self.assertEqual(cm.exception.status, 403, rota)

    def test_membro_so_tickets(self):
        for rota in ('estoque/listar', 'estoque/adicionar', 'clientes/listar', 'clientes/saldo', 'admins/listar',
                     'admins/adicionar', 'equipe/listar', 'equipe/salvar', 'equipe/remover', 'botpai/listar', 'botpai/gerar',
                     'pagamentos/credenciais', 'pagamentos/config', 'config/ver', 'transmitir', 'backup/acao',
                     'integracao_estoque/salvar', 'dashboard', 'notificacoes/listar', 'eventos/estado', 'revenda',
                     'rota/que/nao/existe', ''):
            self.negado(MEMBRO, rota)
        self.negado(MEMBRO, 'eventos/acao', {'acao': 'sac_responder', 'dados': {'id': 1}})
        for rota in ('tickets/listar', 'tickets/ver', 'tickets/responder', 'tickets/fechar', 'eu'):
            papel, u = self.autorizar(MEMBRO, rota)
            self.assertEqual(papel, 'equipe')
            self.assertEqual(u.permissoes, {'tickets'})

    def test_admin_completo_continua_com_tudo(self):
        for rota in ('estoque/listar', 'admins/adicionar', 'equipe/salvar', 'botpai/gerar', 'pagamentos/credenciais',
                     'backup/acao', 'rota/desconhecida'):
            papel, u = self.autorizar(ADMIN, rota)
            self.assertEqual((papel, u.papel), ('admin', 'admin'))

    def test_quem_nao_e_nada_recebe_403(self):
        self.negado(777, 'eu')
        self.negado(10 ** 13 + 5, 'tickets/listar')                # conta do site nunca é equipe

    def test_credenciais_e_backup_nunca_para_equipe(self):
        equipe.salvar(MEMBRO, 'Tudo', list(equipe.CHAVES))
        for rota in ('pagamentos/credenciais', 'backup/estado', 'backup/acao', 'integracao_estoque/salvar',
                     'integracao_estoque/desconectar', 'admins/listar', 'equipe/listar', 'botpai/listar'):
            self.negado(MEMBRO, rota)
        self.assertEqual(self.autorizar(MEMBRO, 'pagamentos/salvar')[0], 'equipe')

    def test_sac_e_natal_separados(self):
        equipe.salvar(MEMBRO, 'SAC', ['sac'])
        self.assertEqual(self.autorizar(MEMBRO, 'eventos/estado')[0], 'equipe')
        for acao in ('sac_responder', 'sac_status'):
            self.autorizar(MEMBRO, 'eventos/acao', {'acao': acao, 'dados': {}})
        self.autorizar(MEMBRO, 'eventos/acao', {'acao': 'config', 'dados': {'sac_ativo': True}})
        for acao, dados in (('natal_responder', {}), ('premio_salvar', {}), ('caixa_enviar', {}), ('natal_anunciar', {}),
                            ('config', {'natal_ativo': True}), ('config', {'sac_ativo': True, 'natal_ativo': True}),
                            ('config', {}), ('acao_nova', {})):
            self.negado(MEMBRO, 'eventos/acao', {'acao': acao, 'dados': dados})
        # o estado devolvido a quem só tem SAC não leva os pedidos de Natal
        u = SimpleNamespace(id=MEMBRO, nome='X', papel='equipe', permissoes={'sac'})
        est = admin_painel._filtrar_eventos(u, {'config': {}, 'natal': {'pedidos': [1]}, 'caixa': {}, 'sac': {'itens': []}})
        self.assertEqual(set(est), {'config', 'sac'})

    def test_eu_mostra_papel_e_permissoes(self):
        u = SimpleNamespace(id=MEMBRO, nome='Suporte')
        admin_painel.autorizar({}, {}, u, '/api/admin/eu', {})
        with patch.object(admin_painel, '_manutencao_estado', return_value=False):
            r = admin_painel.tratar({}, {}, 10 ** 13, '/api/admin/eu', {}, u)
            self.assertEqual((r['papel'], r['permissoes']), ('equipe', ['tickets']))
            a = SimpleNamespace(id=ADMIN, nome='Adm')
            admin_painel.autorizar({}, {}, a, '/api/admin/eu', {})
            r = admin_painel.tratar({}, {}, 10 ** 13, '/api/admin/eu', {}, a)
        self.assertEqual(r['papel'], 'admin')
        self.assertIn('equipe', r['permissoes'])

    def test_remover_membro_corta_acesso_na_hora(self):
        self.autorizar(MEMBRO, 'tickets/listar')
        equipe.remover(MEMBRO)
        self.negado(MEMBRO, 'tickets/listar')

    def test_gate_do_webapp(self):
        handler = object.__new__(webapp._H)
        handler.client_address = ('127.0.0.1', 0)

        def post(rota):
            handler.headers = {'Content-Length': '2'}
            handler.rfile = BytesIO(b'{}')
            handler._resp = Mock()
            handler.path = rota
            handler.do_POST()
            return handler._resp.call_args.args[0]

        membro = SimpleNamespace(id=MEMBRO, nome='Suporte')
        with patch('whatsapp_api.handle', return_value=False), \
             patch.object(webapp, '_auth', return_value=membro), \
             patch.object(admin_painel, 'tratar', return_value={'ok': True}) as tratar, \
             patch('revenda.solicitacoes', return_value=[]):
            self.assertEqual(post('/api/admin/estoque/listar'), 403)
            self.assertEqual(post('/api/admin/equipe/listar'), 403)
            self.assertEqual(post('/api/admin/revenda'), 403)
            tratar.assert_not_called()
            self.assertEqual(post('/api/admin/tickets/listar'), 200)
            equipe.salvar(MEMBRO, None, ['revenda'])
            self.assertEqual(post('/api/admin/revenda'), 200)


class LoginChaveTests(_Base):
    def setUp(self):
        super().setUp()
        p = patch.object(webapp, '_ARQ_LINK_ADM', os.path.join(self.tmp, 'admin_links.json'))
        p.start()
        self.addCleanup(p.stop)
        api = SimpleNamespace(
            CredentialsChange=SimpleNamespace(token_bot=lambda: '123:ABC', id_dono=lambda: 1),
            Admin=SimpleNamespace(verificar_admin=lambda uid: int(uid) == ADMIN))
        p = patch.dict(webapp.G, {'api': api, 'database': SimpleNamespace(load_user_data=lambda uid: {'nome': 'Fulano'})})
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(webapp, '_criar_sessao', return_value='TOKEN')
        self.sessao = p.start()
        self.addCleanup(p.stop)
        webapp._hist_ip.clear()

    def chave(self, uid):
        return f'{uid}.{webapp._adm_chave(uid, webapp._adm_versao(uid))}'

    def test_membro_entra_e_remover_invalida(self):
        equipe.salvar(MEMBRO, 'Maria Suporte', ['tickets'])
        ch = self.chave(MEMBRO)
        r = webapp._admin_entrar_chave('1.1.1.1', ch)
        self.assertEqual(r, {'token': 'TOKEN', 'nome': 'Maria Suporte'})
        equipe.remover(MEMBRO)
        with self.assertRaises(webapp.Erro) as cm:
            webapp._admin_entrar_chave('1.1.1.1', ch)
        self.assertEqual(cm.exception.status, 401)
        # remover pelo painel também troca a versão: mesmo recadastrado, o link antigo não volta a valer
        equipe.salvar(MEMBRO, 'Maria', ['tickets'])
        admin_painel._revogar_link(MEMBRO)
        with self.assertRaises(webapp.Erro):
            webapp._admin_entrar_chave('1.1.1.1', ch)
        self.assertEqual(webapp._admin_entrar_chave('1.1.1.1', self.chave(MEMBRO))['token'], 'TOKEN')

    def test_quem_nao_e_equipe_nem_admin_nao_entra(self):
        with self.assertRaises(webapp.Erro):
            webapp._admin_entrar_chave('1.1.1.1', self.chave(777))
        self.assertEqual(webapp._admin_entrar_chave('1.1.1.1', self.chave(ADMIN))['token'], 'TOKEN')

    def test_codigo_do_painel_so_para_admin_e_equipe(self):
        webapp._pedidos_ip.clear()
        bot = Mock()
        with patch.dict(webapp.G, {'bot': bot}), patch.object(webapp, '_achar_uid', return_value=777):
            # Mesma resposta de quem tem acesso (não revela quem é ADM), mas nenhum código sai nem fica guardado.
            self.assertEqual(webapp._pedir_codigo('2.2.2.2', '777', painel=True), {'ok': True})
        bot.send_message.assert_not_called()
        self.assertNotIn(777, webapp._codigos)

    def test_equipe_nao_mexe_no_proprio_saldo(self):
        u = SimpleNamespace(id=MEMBRO, nome='Membro', papel='equipe', permissoes={'clientes'})
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            admin_painel._cliente_saldo(webapp.G, u, {'id': MEMBRO, 'acao': 'add', 'valor': 50})
        self.assertEqual(cm.exception.status, 403)
        with self.assertRaises(admin_painel.ErroAdmin):
            admin_painel._cliente_ban(webapp.G, u, {'id': MEMBRO})


class TicketResponderTests(_Base):
    def setUp(self):
        super().setUp()
        self.con = sqlite3.connect(':memory:', check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.addCleanup(self.con.close)
        self.con.executescript("""
            CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, numero TEXT, user_id INTEGER, nome TEXT,
                username TEXT, categoria TEXT, status TEXT, criado_em TEXT, atualizado_em TEXT);
            CREATE TABLE ticket_mensagens (id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, remetente TEXT,
                autor_nome TEXT, tipo TEXT, conteudo TEXT, criado_em TEXT, data TEXT);
            INSERT INTO tickets (numero, user_id, nome, status) VALUES ('T-1', 9001, 'Cliente', 'aberto');
        """)
        self.bot = Mock()
        self.G = {'database': SimpleNamespace(_connect=lambda: self.con, _write_lock=threading.RLock()), 'bot': self.bot}
        self.u = SimpleNamespace(id=MEMBRO, nome='Maria', papel='equipe', permissoes={'tickets'})

    def chamar(self, rota, d):
        return admin_painel.tratar(self.G, {}, 10 ** 13, '/api/admin/' + rota, d, self.u)

    def test_responde_pelo_bot_e_grava_como_atendente(self):
        r = self.chamar('tickets/responder', {'id': 1, 'mensagem': 'Olá <b>já vou ver</b>'})
        args, kw = self.bot.send_message.call_args
        self.assertEqual(args[0], 9001)
        self.assertIn('Olá &lt;b&gt;já vou ver&lt;/b&gt;', args[1])
        self.assertIn('Maria', args[1])
        self.assertEqual(kw.get('parse_mode'), 'HTML')
        m = r['mensagens'][-1]
        self.assertEqual((m['remetente'], m['autor_nome'], m['conteudo']), ('atendente', 'Maria', 'Olá <b>já vou ver</b>'))
        self.registrar.assert_called()

    def test_falha_no_envio_nao_grava(self):
        self.bot.send_message.side_effect = RuntimeError('blocked')
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            self.chamar('tickets/responder', {'id': 1, 'mensagem': 'oi'})
        self.assertEqual(cm.exception.status, 502)
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM ticket_mensagens').fetchone()[0], 0)

    def test_validacoes_e_fechar(self):
        with self.assertRaises(admin_painel.ErroAdmin):
            self.chamar('tickets/responder', {'id': 1, 'mensagem': '   '})
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            self.chamar('tickets/responder', {'id': 99, 'mensagem': 'oi'})
        self.assertEqual(cm.exception.status, 404)
        r = self.chamar('tickets/fechar', {'id': 1})
        self.assertEqual(r['ticket']['status'], 'fechado')
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            self.chamar('tickets/responder', {'id': 1, 'mensagem': 'oi'})
        self.assertEqual(cm.exception.status, 409)


if __name__ == '__main__':
    unittest.main()
