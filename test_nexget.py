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
        self.pessoas = Path(self.tmp.name) / 'pessoas.json'
        self.pessoas.write_text('{"pessoa": [{"nome": "Pessoa Arquivo Teste", "cpf": "123.456.789-01"}]}', encoding='utf-8')
        self.pessoas_patch = patch.object(nexget, 'PESSOAS_PATH', str(self.pessoas))
        self.pessoas_patch.start()
        self.fixo = patch.object(nexget, 'pagador_configurado', return_value=None)
        self.fixo.start()
        nexget.salvar_pagador(123, 'Cliente Teste | 12345678901 | cliente@example.com | 11999999999')
    def tearDown(self):
        self.fixo.stop(); self.pessoas_patch.stop(); self.cfg.stop(); self.db.stop(); self.tmp.cleanup()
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
    def test_file_payer_without_registration(self):
        with patch.object(nexget.requests, 'post', return_value=self.response({'id':'tx_example','amount':'10.00','qrcode':'000201test'})) as post:
            nexget.criar(10,999)
            payload = post.call_args.kwargs['json']
            self.assertEqual(payload['debtor_name'], 'Pessoa Arquivo Teste')
            self.assertEqual(payload['debtor_document_number'], '12345678901')
    def test_configured_payer_with_empty_file(self):
        # Filho externo: pessoas.json vazio e pagador definido no painel.
        self.pessoas.write_text('{"pessoa": []}', encoding='utf-8')
        resposta = self.response({'id':'tx_fixo','amount':'10.00','qrcode':'000201test'})
        with patch.object(nexget, 'pagador_configurado', return_value=('98765432100', 'Dono Loja')), \
                patch.object(nexget.requests, 'post', return_value=resposta) as post:
            nexget.criar(10, 999)
            payload = post.call_args.kwargs['json']
            self.assertEqual(payload['debtor_name'], 'Dono Loja')
            self.assertEqual(payload['debtor_document_number'], '98765432100')
    def test_configured_payer_wins_over_file(self):
        with patch.object(nexget, 'pagador_configurado', return_value=('98765432100', 'Dono Loja')):
            self.assertEqual(nexget._pagador_pessoas()['debtor_name'], 'Dono Loja')
    def test_child_backup_has_no_payers(self):
        import os, zipfile
        from backup_manager import BackupManager
        antes = os.getcwd()
        os.chdir(self.tmp.name)
        try:
            for filho, esperado in (('1', False), ('0', True)):
                with patch.dict(os.environ, BOTPAI_FILHO=filho):
                    with zipfile.ZipFile(BackupManager().create_backup()) as z:
                        self.assertEqual('pessoas.json' in z.namelist(), esperado)
        finally:
            os.chdir(antes)
    def test_missing_payer_warns_owner(self):
        self.pessoas.write_text('{"pessoa": []}', encoding='utf-8')
        g = {'bot': Mock(), 'api': Mock()}
        g['api'].CredentialsChange.id_dono.return_value = 42
        mensagem = Mock(chat=Mock(id=999, type='private'))
        with patch.dict('sys.modules', database=Mock()), patch.object(nexget.requests, 'post') as post:
            nexget.enviar(mensagem, 10, g)
            post.assert_not_called()
        self.assertEqual([c.args[0] for c in g['bot'].send_message.call_args_list], [42, 999])
    def test_invalid_payer_file_prevents_request(self):
        for content in ('{}', '{"pessoa": []}', '{"pessoa": [{"nome": "Teste", "cpf": "123"}]}', 'invalid'):
            self.pessoas.write_text(content, encoding='utf-8')
            with patch.object(nexget.requests, 'post') as post:
                with self.assertRaises(ValueError):
                    nexget.criar(10, 123)
                post.assert_not_called()

    def test_http_error_logged_without_sensitive_data(self):
        response = Mock(status_code=422)
        response.json.return_value = {'message': 'Documento invalido', 'errors': {'document': '12345678901', 'name': 'Pessoa Arquivo Teste', 'secret': 'test-secret'}, 'transaction': {'qrcode': 'QR_PRIVADO'}}
        response.raise_for_status.side_effect = nexget.requests.HTTPError(response=response)
        with patch.object(nexget.requests, 'post', return_value=response), patch('builtins.print') as output:
            with self.assertRaises(nexget.requests.HTTPError):
                nexget.criar(10, 123)
        logs = ' '.join(str(call) for call in output.call_args_list)
        self.assertIn('HTTP 422', logs)
        self.assertIn('Documento invalido', logs)
        for private in ('test-secret', 'test-auth', 'QR_PRIVADO', '12345678901', 'Pessoa Arquivo Teste'):
            self.assertNotIn(private, logs)

    def test_refusal_reason_reaches_owner_without_sensitive_data(self):
        response = Mock(status_code=422)
        response.json.return_value = {'reason': 'amount_below_minimum', 'message': 'Recusado: Pessoa Arquivo Teste 12345678901 test-secret'}
        response.raise_for_status.side_effect = nexget.requests.HTTPError(response=response)
        g = {'bot': Mock(), 'api': Mock()}
        g['api'].CredentialsChange.id_dono.return_value = 42
        mensagem = Mock(chat=Mock(id=999, type='private'))
        with patch.dict('sys.modules', database=Mock()), patch.object(nexget.requests, 'post', return_value=response):
            nexget.enviar(mensagem, 10, g)
        dono, cliente = [c.args for c in g['bot'].send_message.call_args_list]
        self.assertEqual((dono[0], cliente[0]), (42, 999))
        self.assertIn('HTTP 422', dono[1])
        self.assertIn('amount_below_minimum', dono[1])
        self.assertNotIn('amount_below_minimum', cliente[1])
        for private in ('test-secret', '12345678901', 'Pessoa Arquivo Teste'):
            self.assertNotIn(private, dono[1])

    def test_timeout_not_retried(self):
        with patch.object(nexget.requests, 'post', side_effect=nexget.requests.Timeout) as post:
            with self.assertRaises(nexget.requests.Timeout): nexget.criar(10,123)
            self.assertEqual(post.call_count,1)

if __name__ == '__main__': unittest.main()
