import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, mock_open


class PagamentoExpiradoTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(Path('central.py').read_text(encoding='utf-8-sig'))
        classe = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Textos')
        func = next(n for n in classe.body if isinstance(n, ast.FunctionDef) and n.name == 'pagamento_expirado')
        self.saldo = Mock(return_value=12.5)
        env = {'InfoUser': SimpleNamespace(saldo=self.saldo),
               'CredentialsChange': SimpleNamespace(user_bot=lambda: 'teste_bot'),
               'open_utf8': mock_open(read_data='{first_name}|{id}|{saldo}|{id_pagamento}|{valor}|{link_afiliado}')}
        exec(compile(ast.Module(body=[func], type_ignores=[]), 'central.py', 'exec'), env)
        self.render = env['pagamento_expirado']

    def test_expiracao_em_thread_sem_message(self):
        texto = self.render(None, 'pix-1', '9.00', chat_id=123)
        self.assertEqual(texto, 'Cliente|123|12.50|pix-1|9.00|https://t.me/teste_bot?start=123')
        self.saldo.assert_called_once_with(123)

    def test_message_continua_compativel(self):
        msg = SimpleNamespace(chat=SimpleNamespace(id=456, first_name='Maria', username='maria'))
        self.assertTrue(self.render(msg, 'pix-2', '5.00').startswith('Maria|456|'))
        self.saldo.assert_called_once_with(456)

    def test_exige_destinatario(self):
        with self.assertRaises(ValueError):
            self.render(None, 'pix-3', '1.00')


if __name__ == '__main__':
    unittest.main()
