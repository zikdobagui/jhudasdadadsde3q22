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

    def card_data(self):
        return dict(name='Cliente Teste',document='12345678901',card_number='4111111111111111',
                    card_cvv='123',card_expiry='12/99',card_holder_name='CLIENTE TESTE',
                    address=dict(street='Rua Teste',number='10',neighborhood='Centro',city='Sao Paulo',state='SP',postal_code='01001000'))

    def test_card_uses_server_amount_and_does_not_store_card_data(self):
        result = self.create()
        token = result['checkout_url'].rsplit('/',1)[1]
        received = []
        response = Mock(ok=True)
        response.json.return_value = {'id':'660e8400-e29b-41d4-a716-446655440111','status':'paid'}
        def submit(*args,**kwargs):
            import copy
            received.append(copy.deepcopy(kwargs['json']))
            return response
        with patch.object(virtualpay,'consultar',return_value='pending'),patch.object(virtualpay,'_headers',return_value={}),patch.object(virtualpay.requests,'post',side_effect=submit):
            self.assertEqual(virtualpay.pagar_cartao(token,dict(self.card_data(),amount=0.01,installments=21)),{'status':'processing'})
            with self.assertRaises(virtualpay.ErroCartao):
                virtualpay.pagar_cartao(token,self.card_data())
        self.assertEqual(len(received),1)
        self.assertEqual(received[0]['amount'],10)
        self.assertEqual(received[0]['installments'],1)
        self.assertEqual(received[0]['type'],'charge')
        self.assertEqual(received[0]['reference'],result['id_pag'])
        self.assertEqual(database.get_user_balance(123),0) # POST never credits
        public = virtualpay.publico(token)
        self.assertEqual(public['cartao'],'submitted')
        stored = Path(virtualpay.DB_PATH).read_bytes()
        for value in [b'4111111111111111',b'CLIENTE TESTE',b'12345678901',b'card_cvv']:
            self.assertNotIn(value,stored)

    def test_card_timeout_blocks_repeated_charges(self):
        token = self.create()['checkout_url'].rsplit('/',1)[1]
        with patch.object(virtualpay,'consultar',return_value='pending'),patch.object(virtualpay,'_headers',return_value={}),patch.object(virtualpay.requests,'post',side_effect=virtualpay.requests.Timeout) as post:
            for _ in range(2):
                with self.assertRaises(virtualpay.ErroCartao):
                    virtualpay.pagar_cartao(token,self.card_data())
            self.assertEqual(post.call_count,1)
        self.assertEqual(virtualpay.publico(token)['cartao'],'uncertain')

    def test_invalid_or_paid_card_attempt_never_posts(self):
        token = self.create()['checkout_url'].rsplit('/',1)[1]
        with patch.object(virtualpay.requests,'post') as post:
            with self.assertRaises(virtualpay.ErroCartao):
                virtualpay.pagar_cartao(token,dict(self.card_data(),card_cvv='x'))
            with patch.object(virtualpay,'consultar',return_value='paid'):
                with self.assertRaises(virtualpay.ErroCartao):
                    virtualpay.pagar_cartao(token,self.card_data())
            post.assert_not_called()

    def test_concurrent_card_submit_creates_one_charge(self):
        token = self.create()['checkout_url'].rsplit('/',1)[1]
        response = Mock(ok=True)
        response.json.return_value = {'id':'660e8400-e29b-41d4-a716-446655440111'}
        def pay(_):
            try:
                virtualpay.pagar_cartao(token,self.card_data())
                return True
            except virtualpay.ErroCartao:
                return False
        with patch.object(virtualpay,'consultar',return_value='pending'),patch.object(virtualpay,'_headers',return_value={}),patch.object(virtualpay.requests,'post',return_value=response) as post:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(pay,range(4)))
            self.assertEqual(sum(results),1)
            self.assertEqual(post.call_count,1)

    def test_card_confirmation_checks_charge_and_reference(self):
        result = self.create()
        card_id = '660e8400-e29b-41d4-a716-446655440111'
        with virtualpay._db() as db:
            db.execute("UPDATE checkouts SET card_id=?,card_state='submitted' WHERE id=?",(card_id,result['id_pag']))
        card = dict(self.transaction,id=card_id,type='charge',payment_method='credit_card',status='paid',reference=result['id_pag'])
        def get(url,**kwargs):
            r = Mock()
            r.json.return_value = self.transaction if url.endswith(self.transaction['id']) else card
            return r
        with patch.object(virtualpay,'_headers',return_value={}),patch.object(virtualpay.requests,'get',side_effect=get):
            self.assertEqual(virtualpay.consultar(result['id_pag'],10),'paid')
            for key,value in [('amount',11),('reference','other'),('type','withdraw'),('payment_method','pix')]:
                old = card[key]
                card[key] = value
                with self.subTest(key=key),self.assertRaises(ValueError):
                    virtualpay.consultar(result['id_pag'],10)
                card[key] = old

    def test_card_post_requires_https_and_same_origin(self):
        import io
        tree = ast.parse(Path('webapp.py').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='_H')
        fn = next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='do_POST')
        scope = dict(_api_antiga=None,_catalogo=None,_comprar=None,_gerar_pix=None,_status_pix=None,json=json)
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'card_route','exec'),scope)
        whatsapp = SimpleNamespace(handle=lambda *args:False)
        with patch.dict('sys.modules',whatsapp_api=whatsapp),patch.object(virtualpay,'pagar_cartao',return_value={'status':'processing'}) as pay:
            for url,origin,expected in [('https://store.example','https://evil.example',403),('http://store.example','http://store.example',503),('https://store.example','https://store.example',200)]:
                scope['url_publica'] = lambda:url
                h = SimpleNamespace(path='/api/checkout/'+'a'*43+'/cartao',headers={'Content-Length':'2','Content-Type':'application/json','Origin':origin},rfile=io.BytesIO(b'{}'),client_address=('127.0.0.1',1000),_resp=Mock())
                scope['do_POST'](h)
                self.assertEqual(h._resp.call_args.args[0],expected)
            self.assertEqual(pay.call_count,1)

    def test_expired_pix_cannot_start_new_card_attempt(self):
        result = self.create()
        token = result['checkout_url'].rsplit('/',1)[1]
        with patch.object(virtualpay,'_consultar_transacao',return_value='expired'),patch.object(virtualpay.requests,'post') as post:
            self.assertEqual(virtualpay.consultar(result['id_pag'],10),'expired')
            with self.assertRaises(virtualpay.ErroCartao):
                virtualpay.pagar_cartao(token,self.card_data())
            post.assert_not_called()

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

    def verifier(self):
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
        return scope['verificar_pagamento'], affiliate

    def test_existing_verifier_routes_virtualpay_and_credits_once(self):
        result = self.create()
        verify, affiliate = self.verifier()
        with patch('time.sleep'),patch.object(virtualpay,'consultar',return_value='paid'):
            verify(123,result['id_pag'],10,1)
            verify(123,result['id_pag'],10,1)
        self.assertEqual(database.get_user_balance(123),11)
        self.assertEqual(affiliate.call_count,1)

    def test_credit_write_failure_is_retried(self):
        result = self.create()
        verify, affiliate = self.verifier()
        credit = database.creditar_virtualpay
        attempts = 0
        def save(*args):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError('temporary disk failure')
            return credit(*args)
        with patch('time.sleep'), patch.object(virtualpay, 'consultar', return_value='paid'), patch.object(database, 'creditar_virtualpay', side_effect=save):
            verify(123, result['id_pag'], 10, 1)
        self.assertEqual(attempts, 2)
        self.assertEqual(database.get_user_balance(123), 11)
        self.assertEqual(affiliate.call_count, 1)

    def test_pushinpay_confirmation_is_idempotent(self):
        verify, affiliate = self.verifier()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'paid'}
        with patch('time.sleep'), patch('requests.get', return_value=response) as get:
            for _ in range(2):
                verify(123, '550e8400-e29b-41d4-a716-446655440000', 10, 1, 'test-token')
        self.assertEqual(database.get_user_balance(123), 11)
        self.assertEqual(affiliate.call_count, 1)
        self.assertEqual(get.call_args.kwargs['timeout'], 20)

    def test_balance_updates_and_deposits_do_not_overwrite_each_other(self):
        def update(i):
            if i % 2:
                database.add_saldo(123, 1)
            else:
                database.creditar_virtualpay(123, 1, 1, f'payment-{i}')
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(update, range(40)))
        self.assertEqual(database.get_user_balance(123), 40)
        self.assertEqual(len(database.load_user_data(123)['pagamentos']), 20)


if __name__ == '__main__':
    unittest.main()
