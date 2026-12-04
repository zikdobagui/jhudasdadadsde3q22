import ast
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import database
import virtualpay


class VirtualPayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for obj, key, val in [(virtualpay, 'DB_PATH', str(Path(self.tmp.name)/'checkout.db')),
                              (database, 'USER_DATA_DIR', self.tmp.name)]:
            p = patch.object(obj, key, val)
            p.start()
            self.addCleanup(p.stop)
        database.initialize_user(123)
        self.transaction = dict(id='550e8400-e29b-41d4-a716-446655440000', copy_paste='PIX_TEST',
                                type='deposit', payment_method='pix', currency='BRL', amount=10, status='pending')

    def create(self):
        response = Mock(ok=True)
        response.json.return_value = self.transaction.copy()
        with patch.object(virtualpay, '_headers', return_value={'x-client-id':'id','x-client-secret':'secret'}), patch.object(virtualpay.requests, 'post', return_value=response) as post, patch.object(virtualpay, 'checkout_url', side_effect=lambda t: 'https://store.example/pagar/'+t):
            result = virtualpay.criar(10, 123)
            self.assertEqual(post.call_count, 1)
            payload = post.call_args.kwargs['json']
            self.assertEqual(payload['type'], 'deposit')
            self.assertEqual(payload['amount'], 10)
            self.assertNotIn('idempotency_key', payload)
        return result

    def test_creation_and_private_checkout(self):
        result = self.create()
        token = result['checkout_url'].rsplit('/',1)[1]
        public = virtualpay.publico(token)
        self.assertEqual(public['status'], 'pending')
        self.assertEqual(public['copia'], 'PIX_TEST')
        self.assertNotIn('uid', public)
        self.assertNotIn('client_secret', public)
        self.assertTrue(result['qr_bytes'].startswith(b'\x89PNG'))
        self.assertIsNone(virtualpay.publico('invalid'))
        self.assertIsNone(virtualpay.publico('a'*43))

    def test_timeout_never_retries_creation(self):
        with patch.object(virtualpay, '_headers', return_value={}), patch.object(virtualpay.requests, 'post', side_effect=virtualpay.requests.Timeout) as post:
            with self.assertRaises(virtualpay.requests.Timeout):
                virtualpay.criar(10,123)
            self.assertEqual(post.call_count,1)

    def test_validate_transaction_before_credit(self):
        response = Mock()
        with patch.object(virtualpay, '_headers', return_value={}), patch.object(virtualpay.requests, 'get', return_value=response):
            for key, val in [('amount',11),('id','wrong'),('currency','USD'),('type','withdraw'),('payment_method','credit_card')]:
                response.json.return_value = dict(self.transaction, **{key:val})
                with self.subTest(key=key), self.assertRaises(ValueError):
                    virtualpay.consultar('virtualpay_'+self.transaction['id'],10)
            response.json.return_value = dict(self.transaction,status='paid')
            self.assertEqual(virtualpay.consultar('virtualpay_'+self.transaction['id'],10),'paid')

    def test_credit_is_atomic_and_idempotent_under_concurrency(self):
        result = self.create()
        with ThreadPoolExecutor(max_workers=4) as pool:
            credited = list(pool.map(lambda _: database.creditar_virtualpay(123,10,11,result['id_pag']), range(8)))
        self.assertEqual(sum(credited),1)
        user = database.load_user_data(123)
        self.assertEqual(user['saldo'],11)
        self.assertEqual(user['total_pagos'],10)
        self.assertEqual(len(user['pagamentos']),1)
        self.assertEqual(virtualpay.publico(result['checkout_url'].rsplit('/',1)[1])['status'],'paid')

    def test_resume_only_uncredited_transactions(self):
        result = self.create()
        virtualpay.atualizar(result['id_pag'],message_id=77)
        with patch('threading.Thread') as thread:
            virtualpay.retomar({'verificar_pagamento':Mock()})
            self.assertEqual(thread.call_args.kwargs['args'],(123,result['id_pag'],10,77))
        database.creditar_virtualpay(123,10,10,result['id_pag'])
        with patch('threading.Thread') as thread:
            virtualpay.retomar({'verificar_pagamento':Mock()})
            thread.assert_not_called()

    def test_payment_buttons(self):
        url = 'https://store.example/pagar/' + 'a'*43
        private = virtualpay.teclado(url).to_dict()['inline_keyboard'][0][0]
        self.assertEqual(private['web_app']['url'], url)
        group = virtualpay.teclado(url, privado=False).to_dict()['inline_keyboard'][0][0]
        self.assertEqual(group['url'], url)
        fallback = virtualpay.teclado(None).to_dict()['inline_keyboard'][0][0]
        self.assertEqual(fallback['callback_data'], 'aguardando')

    def test_checkout_routes(self):
        result = self.create()
        token = result['checkout_url'].rsplit('/',1)[1]
        tree = ast.parse(Path('webapp.py').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='_H')
        fn = next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='do_GET')
        import os
        scope = dict(os=os,_PASTA='webapp_static')
        exec(compile(ast.Module(body=[fn],type_ignores=[]), 'checkout_route', 'exec'),scope)
        whatsapp = SimpleNamespace(handle=lambda *args:False)
        scope.update(_catalogo=None,_comprar=None,_gerar_pix=None,_status_pix=None)
        with patch.dict('sys.modules',whatsapp_api=whatsapp):
            for path in ['/pagar/'+token,'/api/checkout/'+token,'/api/checkout/invalid']:
                h = SimpleNamespace(path=path,_resp=Mock())
                scope['do_GET'](h)
                self.assertEqual(h._resp.call_args.args[0],404 if path.endswith('invalid') else 200)
                if path.startswith('/pagar/'):
                    self.assertIn(b'Copiar codigo Pix',h._resp.call_args.args[1])

    def test_existing_verifier_routes_virtualpay_and_credits_once(self):
        result = self.create()
        # Load only the verifier; never import/start the live Telegram bot.
        tree = ast.parse(Path('bot.py').read_text(encoding='utf-8'))
        fn = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='verificar_pagamento')
        bot = Mock()
        bot.get_chat.return_value = SimpleNamespace(username='test', first_name='Test')
        bonus = SimpleNamespace(valor_minimo_para_bonus=lambda:10,quantidade_bonus=lambda:10)
        api = SimpleNamespace(CredentialsChange=SimpleNamespace(id_dono=lambda:999,BonusPix=bonus))
        affiliate = Mock(return_value=0)
        scope = dict(database=database,bot=bot,api=api,pagar_comissao_afiliado=affiliate)
        exec(compile(ast.Module(body=[fn],type_ignores=[]), 'bot_verifier', 'exec'),scope)
        with patch('time.sleep'),patch.object(virtualpay,'consultar',return_value='paid'):
            scope['verificar_pagamento'](123,result['id_pag'],10,1)
            scope['verificar_pagamento'](123,result['id_pag'],10,1)
        self.assertEqual(database.get_user_balance(123),11)
        self.assertEqual(affiliate.call_count,1)


if __name__ == '__main__':
    unittest.main()
