"""Compra pela API entra no histórico de quem pagou, com data e login. Dados fictícios."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import api_catalogo
import central
import database
import webapp


class ComprasApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        antes = os.getcwd()
        self.addCleanup(os.chdir, antes)
        os.chdir(self.tmp.name)
        os.makedirs('historicos')
        self.acessos = [{'nome': 'Netflix', 'valor': 12, 'email': 'a@x.test', 'senha': 's1', 'duracao': '30'},
                        {'nome': 'Curso', 'valor': 5, 'email': 'b@x.test', 'senha': 's2', 'duracao': 'vitalício'}]
        for p in (patch.object(database, 'USER_DATA_DIR', 'users'),
                  patch.object(api_catalogo, '_load_credentials', return_value={}),
                  patch.object(api_catalogo, '_load_acessos', lambda: {'acessos': self.acessos}),
                  patch.object(api_catalogo, '_save_acessos')):
            p.start()
            self.addCleanup(p.stop)
        database.initialize_user(7, 'dono')
        database.update_user_balance(7, 20)

    def test_compra_aparece_no_historico_do_usuario(self):
        self.assertTrue(api_catalogo.reservar_primeiro_acesso('netflix', 'BF-1', '55', 'v1', '7')[0])
        self.assertTrue(api_catalogo.reservar_primeiro_acesso('curso', 'BF-1', '55', 'v2', '7')[0])
        dados = database.load_user_data(7)
        self.assertEqual((dados['saldo'], dados['total_compras']), (3.0, 2))
        compra = dados['compras'][0]
        self.assertEqual((compra['servico'], compra['valor'], compra['email'], compra['senha'], compra['origem']),
                         ('Netflix', 12.0, 'a@x.test', 's1', 'api'))
        self.assertRegex(compra['data'], r'^\d\d/\d\d/\d{4} às \d\d:\d\d:\d\d$')
        self.assertIn('expira_em', compra)
        self.assertNotIn('expira_em', dados['compras'][1])   # sem prazo em dias não derruba a venda

    def test_saldo_insuficiente_nao_cria_compra(self):
        database.update_user_balance(7, -15)
        self.assertEqual(api_catalogo.reservar_primeiro_acesso('netflix', reseller_admin_id='7')[1],
                         'insufficient_reseller_balance')
        self.assertEqual(database.load_user_data(7)['compras'], [])

    def test_telas_mostram_as_novas_e_as_antigas(self):
        dados = database.load_user_data(7)
        dados['compras_fornecedor'] = [{'servico': 'HBO', 'valor': 9, 'child_bot_id': 'BF-1'}]
        database.save_user_data(7, dados)
        api_catalogo.reservar_primeiro_acesso('netflix', 'BF-1', '55', 'v1', '7')
        with patch.object(central, 'load_user_data', database.load_user_data), \
                patch.object(central.CredentialsChange, 'user_bot', return_value='bot'):
            self.assertTrue(central.InfoUser.fazer_txt_do_historico(7))
        with open('historicos/7.txt', encoding='utf-8') as f:
            texto = f.read()
        self.assertIn('Serviço: HBO (via API)\nValor: 9\nEmail: \nSenha: \nData: não registrada', texto)
        self.assertIn('Serviço: Netflix (via API)\nValor: 12.0\nEmail: a@x.test', texto)
        G = {'api': SimpleNamespace(InfoUser=SimpleNamespace(saldo=lambda uid: 8)), 'database': database}
        with patch.object(webapp, 'G', G), patch('whatsapp_api.profile_code', return_value=''), \
                patch.object(webapp, '_prefs', return_value={'avatar': {}}), patch.object(webapp, '_avatar_pub'), \
                patch.object(webapp, '_nome_exib', return_value='Dono'), patch.object(webapp, '_vip'), \
                patch.object(webapp, '_indicacoes'):
            perfil = webapp._perfil(SimpleNamespace(id=7, username='dono'))
        self.assertEqual([c['nome'] for c in perfil['compras']], ['Netflix · via API', 'HBO · via API'])
        self.assertEqual((perfil['total_compras'], perfil['total_gasto']), (2, 21.0))


if __name__ == '__main__':
    unittest.main()
