import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import nexget

class NexGetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = patch.object(nexget, 'DB_PATH', str(Path(self.tmp.name)/'test.db'))
        self.db.start()
        self.cfg = patch.object(nexget, 'config', return_value={'authorization':'test-auth','api_secret':'test-secret'})
        self.cfg.start()
        nexget.salvar_pagador(123, 'Cliente Teste | 12345678901 | cliente@example.com | 11999999999')
    def tearDown(self):
        self.cfg.stop(); self.db.stop(); self.tmp.cleanup()
    def response(self, transaction):
        return Mock(json=Mock(return_value={'status':'success','transaction':transaction}))
    def create(self):
        with patch.object(nexget.requests, 'post', return_value=self.response({'id':'tx_test','amount':'10.00','qrcode':'000201test'})) as post:
            result = nexget.criar(10, 123)
            kwargs = post.call_args.kwargs
            self.assertEqual(kwargs['json']['method_pay'], 'pix')
            self.assertNotIn('splits', kwargs['json'])
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer test-auth')
            self.assertTrue(8 <= len(kwargs['headers']['Idempotency-Key']) <= 120)
            self.assertNotIn('api_secret', kwargs['json'])
        return result
    def test_authorization_normalization(self):
        for token in ('test-auth', ' Bearer test-auth ', 'bearer test-auth'):
            with patch.object(nexget, 'config', return_value={'authorization': token, 'api_secret': ' test-secret '}):
                headers = nexget._headers()
                self.assertEqual(headers['Authorization'], 'Bearer test-auth')
                self.assertEqual(headers['X-API-Secret'], 'test-secret')

    def test_creation_and_statuses(self):
        r = self.create()
        for status in ('pending','processing','paid','failed','expired','refunded'):
            with patch.object(nexget.requests, 'get', return_value=self.response({'id':'tx_test','status':status})):
                self.assertEqual(nexget.consultar(r['id_pag'],10),status)
    def test_mismatched_transaction(self):
        r=self.create()
        for d in ({'id':'other','status':'paid'}, {'id':'tx_test','status':'paid','amount':'20'}, {'id':'tx_test','status':'approved'}):
            with patch.object(nexget.requests, 'get', return_value=self.response(d)):
                with self.assertRaises(ValueError): nexget.consultar(r['id_pag'],10)
    def test_invalid_amount(self):
        for value in ('NaN','Infinity',0,-1,'1.001'):
            with self.assertRaises(ValueError): nexget.criar(value,123)
    def test_example_payer_without_registration(self):
        with patch.object(nexget.requests, 'post', return_value=self.response({'id':'tx_example','amount':'10.00','qrcode':'000201test'})) as post:
            nexget.criar(10,999)
            payload = post.call_args.kwargs['json']
            for key, value in nexget.PAGADOR_EXEMPLO.items():
                self.assertEqual(payload[key], value)
    def test_http_error_logged_without_sensitive_data(self):
        response = Mock(status_code=422)
        response.json.return_value = {'message': 'Documento invalido', 'errors': {'document': nexget.PAGADOR_EXEMPLO['debtor_document_number'], 'secret': 'test-secret'}, 'transaction': {'qrcode': 'QR_PRIVADO'}}
        response.raise_for_status.side_effect = nexget.requests.HTTPError(response=response)
        with patch.object(nexget.requests, 'post', return_value=response), patch('builtins.print') as output:
            with self.assertRaises(nexget.requests.HTTPError):
                nexget.criar(10, 123)
        logs = ' '.join(str(call) for call in output.call_args_list)
        self.assertIn('HTTP 422', logs)
        self.assertIn('Documento invalido', logs)
        for private in ('test-secret', 'test-auth', 'QR_PRIVADO', nexget.PAGADOR_EXEMPLO['debtor_document_number']):
            self.assertNotIn(private, logs)

    def test_timeout_not_retried(self):
        with patch.object(nexget.requests, 'post', side_effect=nexget.requests.Timeout) as post:
            with self.assertRaises(nexget.requests.Timeout): nexget.criar(10,123)
            self.assertEqual(post.call_count,1)

if __name__ == '__main__': unittest.main()
