import json
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import revenda
import webapp


class RevendaTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        def escrever(sql, params=()):
            self.conn.execute(sql, params)
            self.conn.commit()
        self.catalog = [{'nome': 'Produto A', 'preco': 10, 'estoque': 3,
                         'descricao': '30 dias', 'duracao': 30, 'img': '/img'}]
        self.w = SimpleNamespace(_escrever=escrever, Erro=webapp.Erro,
            G={'database': SimpleNamespace(_connect=lambda: self.conn,
                compras_antigas_api=lambda dados: [], load_user_data=lambda uid: {'compras': []}),
               'api': SimpleNamespace(InfoUser=SimpleNamespace(saldo=lambda uid: 50))},
            _catalogo=lambda: self.catalog, _cfg=lambda: {}, _suporte=lambda: '')
        self.u = SimpleNamespace(id=123, nome='Maria')

    def call(self, route, data=None, user=None):
        with patch('admin_painel.eh_admin', return_value=False):
            return revenda.tratar(self.w, '/api/revenda'+route, data or {}, user or self.u)

    def test_catalogo_mostra_so_o_custo(self):
        """Os preços de venda são de cada bot (test_precos_bot.py); aqui não existe mais regra compartilhada."""
        revenda._ler(self.w, self.u.id)
        revenda._salvar(self.w, self.u.id, {'precos': {'Produto A': 14}, 'regra_geral': {'modo': 'acrescimo', 'valor': 70}})
        resposta = self.call('')
        self.assertEqual(resposta['produtos'], [{'nome': 'Produto A', 'descricao': '30 dias', 'estoque': 3,
                                                 'img': '/img', 'duracao': 30, 'custo': 10.0}])
        self.assertNotIn('regra_geral', resposta)
        for rota in ('/preco', '/regra-geral'):
            with self.assertRaises(webapp.Erro) as erro:
                self.call(rota, {'nome': 'Produto A', 'modo': 'percentual', 'preco': 20, 'valor': 20})
            self.assertEqual(erro.exception.status, 404)

    def test_pedido_aluguel_persistente_sem_cobranca_e_sem_token(self):
        self.call('/alugar', {'loja': 'Minha loja', 'username': '@minhaloja_bot', 'token_bot': 'segredo'})
        pedido = self.call('')['aluguel']
        self.assertEqual(pedido['status'], 'pendente')
        self.assertNotIn('segredo', json.dumps(pedido))
        self.call('/alugar', {'loja': 'Outra loja', 'username': '@outro_bot'})
        self.assertEqual(self.call('')['aluguel'], pedido)
        self.assertEqual(revenda.solicitacoes(self.w)[0]['uid'], 123)

    def test_rejeita_token_no_campo_username(self):
        with self.assertRaises(webapp.Erro):
            self.call('/alugar', {'loja': 'Loja', 'username': '123:segredo'})

    def test_bots_nao_vazam_token_ou_bot_de_outro_dono(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp) / 'bot_pai' / 'data'
            pasta.mkdir(parents=True)
            (pasta / 'bots.json').write_text(json.dumps([
                {'id': 1, 'owner_id': 123, 'token': 'secreto', 'name': 'Minha loja'},
                {'id': 2, 'owner_id': 456, 'token': 'outro'}]), encoding='utf-8')
            with patch.object(revenda, 'BASE', Path(tmp)):
                bots = revenda._bots(123)
        self.assertEqual(len(bots), 1)
        self.assertNotIn('token', bots[0])

    def test_solicitacao_status_admin(self):
        self.call('/alugar', {'loja': 'Loja'})
        revenda.atualizar_solicitacao(self.w, 123, 'em_contato')
        self.assertEqual(self.call('')['aluguel']['status'], 'em_contato')
        with self.assertRaises(webapp.Erro):
            revenda.atualizar_solicitacao(self.w, 123, 'active')

    def test_rotas_revenda_exigem_login_e_admin(self):
        # Executa o handler real sem abrir porta ou importar o bot principal.
        from io import BytesIO
        handler = object.__new__(webapp._H)
        handler.headers = {'Content-Length': '2'}
        handler.rfile = BytesIO(b'{}')
        handler.client_address = ('127.0.0.1', 0)
        handler._resp = Mock()
        with patch('whatsapp_api.handle', return_value=False), \
             patch.object(webapp, '_auth', side_effect=webapp.Erro('Faça login.', 401)):
            handler.path = '/api/revenda'
            handler.do_POST()
        self.assertEqual(handler._resp.call_args.args[0], 401)
        handler.rfile = BytesIO(b'{}')
        with patch('whatsapp_api.handle', return_value=False), \
             patch.object(webapp, '_auth', return_value=self.u), \
             patch('admin_painel.eh_admin', return_value=False):
            handler.path = '/api/admin/revenda'
            handler.do_POST()
        self.assertEqual(handler._resp.call_args.args[0], 403)


if __name__ == '__main__':
    unittest.main()
