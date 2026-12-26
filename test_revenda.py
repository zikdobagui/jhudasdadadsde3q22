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
                load_user_data=lambda uid: {'compras': []}),
               'api': SimpleNamespace(InfoUser=SimpleNamespace(saldo=lambda uid: 50))},
            _catalogo=lambda: self.catalog, _cfg=lambda: {}, _suporte=lambda: '')
        self.u = SimpleNamespace(id=123, nome='Maria')

    def call(self, route, data=None, user=None):
        with patch('admin_painel.eh_admin', return_value=False):
            return revenda.tratar(self.w, '/api/revenda'+route, data or {}, user or self.u)

    def test_precos_isolados_por_usuario(self):
        self.call('/preco', {'nome': 'Produto A', 'preco': '15,50'})
        self.assertEqual(self.call('')['produtos'][0]['margem'], 5.5)
        outro = SimpleNamespace(id=456, nome='João')
        self.assertEqual(self.call('', user=outro)['produtos'][0]['preco'], 10)

    def test_rejeita_precos_invalidos_e_abaixo_do_custo(self):
        for preco in ('NaN', 'Infinity', '-2', '9.99', 'abc', '100001'):
            with self.subTest(preco=preco), self.assertRaises(webapp.Erro):
                self.call('/preco', {'nome': 'Produto A', 'preco': preco})

    def test_margem_percentual_acompanha_custo(self):
        self.call('/preco', {'nome': 'Produto A', 'modo': 'percentual', 'preco': 20})
        self.assertEqual(self.call('')['produtos'][0]['preco'], 12)
        self.catalog[0]['preco'] = 15
        produto = self.call('')['produtos'][0]
        self.assertEqual(produto['preco'], 18)
        self.assertEqual(produto['valor_regra'], 20)
        self.assertEqual(produto['modo'], 'percentual')

    def test_regra_geral_percentual_substitui_individuais_e_cobre_novos(self):
        self.call('/preco', {'nome': 'Produto A', 'preco': 99})
        self.call('/regra-geral', {'modo': 'percentual', 'valor': 20})
        self.catalog.append({'nome': 'Novo produto', 'preco': 20, 'estoque': 5})
        self.assertEqual([p['preco'] for p in self.call('')['produtos']], [12, 24])
        self.catalog[0]['preco'] = 15
        self.assertEqual(self.call('')['produtos'][0]['preco'], 18)

    def test_preco_individual_prevalece_sobre_regra_geral(self):
        self.catalog.append({'nome': 'Produto B', 'preco': 30, 'estoque': 1})
        self.call('/preco', {'nome': 'Produto B', 'preco': 99})
        self.call('/regra-geral', {'modo': 'acrescimo', 'valor': 5})
        self.call('/preco', {'nome': 'Produto A', 'preco': 22})
        self.assertEqual([p['preco'] for p in self.call('')['produtos']], [22, 35])
        self.call('/regra-geral', {'modo': 'acrescimo', 'valor': 6})
        self.assertEqual([p['preco'] for p in self.call('')['produtos']], [16, 36])

    def test_porcentagem_geral_bloqueia_preco_individual(self):
        self.call('/regra-geral', {'modo': 'acrescimo', 'valor': 5})
        self.call('/preco', {'nome': 'Produto A', 'preco': 22})
        self.call('/regra-geral', {'modo': 'percentual', 'valor': 20})
        with self.assertRaises(webapp.Erro):
            self.call('/preco', {'nome': 'Produto A', 'preco': 100})
        self.assertEqual(self.call('')['produtos'][0]['preco'], 12)

    def test_lucro_fixo_geral_e_isolamento_por_conta(self):
        self.call('/regra-geral', {'modo': 'acrescimo', 'valor': '5,00'})
        self.catalog.append({'nome': 'Produto B', 'preco': 30, 'estoque': 1})
        self.assertEqual([p['preco'] for p in self.call('')['produtos']], [15, 35])
        outro = SimpleNamespace(id=456, nome='Outro revendedor')
        self.assertEqual(self.call('', user=outro)['produtos'][0]['preco'], 10)

    def test_regra_geral_invalida_preserva_a_anterior(self):
        self.call('/regra-geral', {'modo': 'percentual', 'valor': 20})
        for modo, valor in [('percentual', 'NaN'), ('acrescimo', -1), ('fixo', 10), ('percentual', 10001)]:
            with self.subTest(modo=modo, valor=valor), self.assertRaises(webapp.Erro):
                self.call('/regra-geral', {'modo': modo, 'valor': valor})
        self.assertEqual(self.call('')['regra_geral'], {'modo': 'percentual', 'valor': 20})

    def test_preco_fixo_permanece_com_custo_menor(self):
        self.call('/preco', {'nome': 'Produto A', 'modo': 'fixo', 'preco': 15})
        self.catalog[0]['preco'] = 8
        self.assertEqual(self.call('')['produtos'][0]['preco'], 15)

    def test_preco_legado_continua_fixo(self):
        revenda._ler(self.w, self.u.id)
        revenda._salvar(self.w, self.u.id, {'precos': {'Produto A': 14}})
        self.assertEqual(self.call('')['produtos'][0]['preco'], 14)

    def test_rejeita_percentual_invalido(self):
        for valor in ('NaN', '-1', '10001'):
            with self.subTest(valor=valor), self.assertRaises(webapp.Erro):
                self.call('/preco', {'nome': 'Produto A', 'modo': 'percentual', 'preco': valor})

    def test_mudanca_de_custo_nao_exibe_prejuizo_como_lucro(self):
        self.call('/preco', {'nome': 'Produto A', 'preco': 12})
        self.catalog[0]['preco'] = 14
        self.assertEqual(self.call('')['produtos'][0]['margem'], 0)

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
