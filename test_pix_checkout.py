import ast
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import database
import pix_checkout

COPIA = ('00020101021226860014br.gov.bcb.pix2564qrpix.bcb.gov.br/pix/v2/cobv/9d36b84f-c70b-478f-b95c-'
         '12729b90ca255204000053039865406100.005802BR5913LOJA EXEMPLO6009SAO PAULO62070503***6304ABCD')
SITE = 'https://loja.example'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for obj, key, val in [(pix_checkout, 'DB_PATH', str(Path(self.tmp.name) / 'pix_checkout.db')),
                              (database, 'USER_DATA_DIR', self.tmp.name)]:
            p = patch.object(obj, key, val)
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('BOTPAI_FILHO', None)
        pix_checkout._limites.clear()

    def https(self, url=SITE):
        return patch.object(pix_checkout, 'base_publica', return_value=url)


class CheckoutStoreTests(Base):
    def test_register_lookup_and_status(self):
        with self.https():
            url = pix_checkout.registrar('123456', 42, 10, COPIA, 15, 'mercado_pago')
        self.assertTrue(url.startswith(SITE + '/pagar/'))
        token = url.rsplit('/', 1)[1]
        self.assertRegex(token, r'^[A-Za-z0-9_-]{43}$')
        data = pix_checkout.publico(token)
        self.assertEqual(data['status'], 'pending')
        self.assertEqual(data['valor'], 10)
        self.assertEqual(data['copia'], COPIA)
        self.assertTrue(0 < data['restante'] <= 900)
        pix_checkout.marcar('123456', 'paid')
        self.assertEqual(pix_checkout.publico(token)['status'], 'paid')
        pix_checkout.marcar('123456', 'expired')  # paid is final
        self.assertEqual(pix_checkout.publico(token)['status'], 'paid')

    def test_tokens_are_unique_and_random(self):
        with self.https():
            urls = {pix_checkout.registrar(f'id{i}', 1, 5, COPIA, 15) for i in range(20)}
        self.assertEqual(len(urls), 20)

    def test_public_data_does_not_leak(self):
        with self.https():
            token = pix_checkout.registrar('pay-secret-id', 777, 10, COPIA, 15).rsplit('/', 1)[1]
        data = pix_checkout.publico(token)
        self.assertEqual(set(data), {'valor', 'copia', 'status', 'restante', 'loja', 'qr'})
        self.assertNotIn('777', json.dumps(data))
        self.assertNotIn('pay-secret-id', json.dumps(data))
        for bad in [None, '', 'invalid', 'a' * 43, token[:-1], token + 'x', '../' + token, 1234]:
            self.assertIsNone(pix_checkout.publico(bad))

    def test_lookup_without_database_does_not_create_it(self):
        self.assertIsNone(pix_checkout.publico('a' * 43))
        pix_checkout.marcar('x', 'paid')
        self.assertFalse(os.path.exists(pix_checkout.DB_PATH))

    def test_paid_detected_from_user_payments_and_expiry(self):
        database.initialize_user(42)
        with self.https():
            token = pix_checkout.registrar('mp-1', 42, 10, COPIA, 15).rsplit('/', 1)[1]
            token2 = pix_checkout.registrar('mp-2', 42, 10, COPIA, 15).rsplit('/', 1)[1]
        database.creditar_virtualpay(42, 10, 10, 'mp-1')
        self.assertEqual(pix_checkout.publico(token)['status'], 'paid')
        with pix_checkout._db() as db:
            db.execute('UPDATE checkouts SET expira_em=? WHERE token=?', (time.time() - 600, token2))
        self.assertEqual(pix_checkout.publico(token2)['status'], 'expired')


class FallbackAndMessageTests(Base):
    def bot(self):
        bot = Mock()
        bot.send_photo.return_value = SimpleNamespace(message_id=99)
        return bot

    def test_no_https_site_falls_back_to_qr_in_chat(self):
        import webapp
        for url in [None, '', 'http://loja.example', 'ftp://x']:
            with self.subTest(url=url), patch.object(webapp, 'url_publica', return_value=url):
                self.assertIsNone(pix_checkout.base_publica())
                self.assertIsNone(pix_checkout.registrar('1', 1, 10, COPIA, 15))
                bot = self.bot()
                sent, link = pix_checkout.enviar(bot, 1, 10, '1', COPIA, expira_min=15, legenda_fallback='LEGENDA <code>x</code>')
                self.assertIsNone(link)
                kwargs = bot.send_photo.call_args.kwargs
                self.assertEqual(kwargs['caption'], 'LEGENDA <code>x</code>')
                rows = kwargs['reply_markup'].to_dict()['inline_keyboard']
                self.assertEqual(rows, [[{'text': pix_checkout.BOTAO_AGUARDANDO, 'callback_data': 'aguardando'}]])
                self.assertTrue(bot.send_photo.call_args.args[1].getvalue().startswith(b'\x89PNG'))
        self.assertFalse(os.path.exists(pix_checkout.DB_PATH))

    def test_https_site_sends_one_photo_with_mini_app_button(self):
        bot = self.bot()
        with self.https():
            sent, url = pix_checkout.enviar(bot, 5, 10, 'abc', COPIA, expira_min=15, legenda_fallback='OLD',
                                            texto_aguardando='⏰ AGUARDANDO')
        self.assertEqual(bot.send_photo.call_count, 1)
        bot.send_message.assert_not_called()
        rows = bot.send_photo.call_args.kwargs['reply_markup'].to_dict()['inline_keyboard']
        self.assertEqual(rows[0][0]['text'], pix_checkout.BOTAO_ABRIR)
        self.assertEqual(rows[0][0]['web_app']['url'], url)
        self.assertEqual(rows[1][0]['callback_data'], 'aguardando')
        caption = bot.send_photo.call_args.kwargs['caption']
        self.assertLessEqual(len(caption), 1024)
        self.assertIn('R$ 10,00', caption)
        with pix_checkout._db() as db:
            self.assertEqual(db.execute('SELECT message_id FROM checkouts').fetchone()[0], 99)

    def test_group_chat_uses_url_button(self):
        bot = self.bot()
        with self.https():
            _, url = pix_checkout.enviar(bot, -100, 10, 'abc', COPIA, privado=False)
        button = bot.send_photo.call_args.kwargs['reply_markup'].to_dict()['inline_keyboard'][0][0]
        self.assertEqual(button['url'], url)
        self.assertNotIn('web_app', button)

    def test_existing_checkout_url_is_reused(self):
        bot = self.bot()
        url = SITE + '/pagar/' + 'b' * 43
        _, link = pix_checkout.enviar(bot, 5, 10, 'virtualpay_x', COPIA, url_checkout=url)
        self.assertEqual(link, url)
        self.assertFalse(os.path.exists(pix_checkout.DB_PATH))

    def test_image_is_valid_png(self):
        from PIL import Image
        for logo in [None, 'webapp_static/pwa/logo-256.png' if os.path.exists('webapp_static/pwa/logo-256.png') else None]:
            png = pix_checkout.imagem(COPIA, 1234.5, 'Loja de Natal', logo)
            self.assertTrue(png.startswith(b'\x89PNG'))
            img = Image.open(io.BytesIO(png))
            img.verify()
            self.assertEqual(Image.open(io.BytesIO(png)).size, (900, 1300))

    def test_image_failure_still_sends_plain_qr(self):
        bot = self.bot()
        with self.https(None), patch.object(pix_checkout, 'imagem', side_effect=OSError('font')):
            pix_checkout.enviar(bot, 1, 10, '1', COPIA, qr_bytes=b'\x89PNG-gateway')
        self.assertEqual(bot.send_photo.call_args.args[1].getvalue(), b'\x89PNG-gateway')


class ChildStoreTests(Base):
    def licenca(self, valido=True):
        def fn(d):
            ok = valido and d.get('segredo') == 'segredo-ok' and d.get('runner_id') == 'runner-ok'
            return {'valido': ok, 'nome_loja': 'Loja Filha'}
        return patch.dict('sys.modules', botpai_servidor=SimpleNamespace(licenca=fn))

    def body(self, bot_id='AAA111', **kw):
        d = dict(bot_id=bot_id, segredo='segredo-ok', runner_id='runner-ok', acao='registrar',
                 token='c' * 43, valor=10, copia=COPIA, expira_em=time.time() + 900, loja='Loja Filha')
        d.update(kw)
        return d

    def test_child_registration_requires_valid_license(self):
        with self.licenca():
            with self.assertRaises(pix_checkout.ErroCheckout) as ctx:
                pix_checkout.receber_filho(self.body(segredo='errado'))
            self.assertEqual(ctx.exception.status, 403)
            self.assertIsNone(pix_checkout.publico('c' * 43))
            self.assertEqual(pix_checkout.receber_filho(self.body()), {'ok': True})
        data = pix_checkout.publico('c' * 43)
        self.assertEqual((data['valor'], data['loja'], data['status']), (10, 'Loja Filha', 'pending'))

    def test_child_input_validation(self):
        with self.licenca():
            for kw in [dict(token='short'), dict(valor='x'), dict(valor=0), dict(copia='<script>\n'),
                       dict(copia='x' * 2000), dict(acao='apagar')]:
                with self.subTest(kw=kw), self.assertRaises(pix_checkout.ErroCheckout):
                    pix_checkout.receber_filho(self.body(**kw))

    def test_child_can_only_update_its_own_tokens(self):
        with self.licenca():
            pix_checkout.receber_filho(self.body())
            with self.assertRaises(pix_checkout.ErroCheckout):
                pix_checkout.receber_filho(self.body(bot_id='OUTRO'))  # token belongs to another bot
            self.assertEqual(pix_checkout.receber_filho(self.body(bot_id='OUTRO', acao='status', status='canceled')), {'ok': False})
            self.assertEqual(pix_checkout.publico('c' * 43)['status'], 'pending')
            pix_checkout.receber_filho(self.body(acao='status', status='paid'))
        self.assertEqual(pix_checkout.publico('c' * 43)['status'], 'paid')

    def test_child_rate_limit(self):
        with self.licenca():
            with self.assertRaises(pix_checkout.ErroCheckout) as ctx:
                for i in range(200):
                    pix_checkout.receber_filho(self.body(acao='status', status='pending'), ip='1.2.3.4')
        self.assertEqual(ctx.exception.status, 429)

    def test_child_process_relays_to_bot_pai_site(self):
        os.environ['BOTPAI_FILHO'] = '1'
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)
        Path('licenca.json').write_text(json.dumps({'api_url': SITE, 'bot_id': 'AAA111', 'segredo': 's3', 'runner_id': 'r1'}))
        response = Mock()
        response.json.return_value = {'ok': True}
        with patch('requests.post', return_value=response) as post:
            url = pix_checkout.registrar('misticpay_1', 42, 10, COPIA, 15, 'misticpay')
        self.assertTrue(url.startswith(SITE + '/pagar/'))
        self.assertEqual(post.call_args.args[0], SITE + pix_checkout.ROTA_FILHO)
        # Modo --local: POST interno em 127.0.0.1, link publico vindo de BOTPAI_PAINEL_URL.
        Path('licenca.json').write_text(json.dumps({'api_url': 'http://127.0.0.1:8080', 'bot_id': 'AAA111', 'segredo': 's3', 'runner_id': 'r1'}))
        os.environ['BOTPAI_PAINEL_URL'] = 'https://publico.example/botpai'
        with patch('requests.post', return_value=response) as post:
            url = pix_checkout.registrar('misticpay_5', 42, 10, COPIA, 15, 'misticpay')
        self.assertTrue(url.startswith('https://publico.example/pagar/'))
        self.assertEqual(post.call_args.args[0], 'http://127.0.0.1:8080' + pix_checkout.ROTA_FILHO)
        sent = post.call_args.kwargs['json']
        self.assertEqual(sent['token'], url.rsplit('/', 1)[1])
        self.assertNotIn('uid', sent)
        self.assertNotIn('id_pag', sent)
        # Site offline: the child falls back to the in-chat QR.
        with patch('requests.post', side_effect=OSError('offline')) as post:
            self.assertIsNone(pix_checkout.registrar('misticpay_2', 42, 10, COPIA, 15))
            self.assertEqual(post.call_count, 1)
        os.environ['BOTPAI_PAINEL_URL'] = 'http://publico.example/botpai'
        # http site: never relays, never offers the Mini App.
        Path('licenca.json').write_text(json.dumps({'api_url': 'http://x', 'bot_id': 'A', 'segredo': 's', 'runner_id': 'r'}))
        with patch('requests.post') as post:
            self.assertIsNone(pix_checkout.registrar('misticpay_3', 42, 10, COPIA, 15))
            post.assert_not_called()

    def test_child_status_is_relayed(self):
        os.environ['BOTPAI_FILHO'] = '1'
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)
        Path('licenca.json').write_text(json.dumps({'api_url': SITE, 'bot_id': 'AAA111', 'segredo': 's3', 'runner_id': 'r1'}))
        response = Mock()
        response.json.return_value = {'ok': True}
        with patch('requests.post', return_value=response) as post, \
                patch('threading.Thread', side_effect=lambda target, daemon: SimpleNamespace(start=target)):
            url = pix_checkout.registrar('misticpay_9', 42, 10, COPIA, 15)
            pix_checkout.marcar('misticpay_9', 'paid')
        self.assertEqual(post.call_args.kwargs['json']['acao'], 'status')
        self.assertEqual(post.call_args.kwargs['json']['status'], 'paid')
        self.assertEqual(post.call_args.kwargs['json']['token'], url.rsplit('/', 1)[1])


class RouteTests(Base):
    def setUp(self):
        super().setUp()
        import virtualpay
        p = patch.object(virtualpay, 'DB_PATH', str(Path(self.tmp.name) / 'virtualpay.db'))
        p.start()
        self.addCleanup(p.stop)

    def handler(self, name, scope):
        tree = ast.parse(Path('webapp.py').read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == '_H')
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == name)
        scope.update(_catalogo=None, _comprar=None, _gerar_pix=None, _status_pix=None)
        exec(compile(ast.Module(body=[fn], type_ignores=[]), 'route', 'exec'), scope)
        return scope[name]

    def test_public_routes_serve_generic_checkout(self):
        with self.https():
            token = pix_checkout.registrar('mp-9', 42, 10, COPIA, 15).rsplit('/', 1)[1]
        do_get = self.handler('do_GET', dict(os=os, _PASTA='webapp_static'))
        with patch.dict('sys.modules', whatsapp_api=SimpleNamespace(handle=lambda *a: False)):
            for path, code in [('/pagar/' + token, 200), ('/api/checkout/' + token, 200),
                               ('/api/checkout/' + 'z' * 43, 404), ('/pagar/invalid', 404)]:
                h = SimpleNamespace(path=path, _resp=Mock())
                do_get(h)
                self.assertEqual(h._resp.call_args.args[0], code, path)
                body = h._resp.call_args.args[1]
                if path.startswith('/api/') and code == 200:
                    self.assertNotIn('uid', body)
                    self.assertNotIn('id_pag', body)
                if path.startswith('/pagar/') and code == 200:
                    self.assertIn(b'Copiar codigo Pix', body)

    def test_favicon_da_loja(self):
        do_get = self.handler('do_GET', dict(os=os, re=__import__('re'), _PASTA='webapp_static', _rota_antiga_get=lambda p: False))
        with patch.dict('sys.modules', whatsapp_api=SimpleNamespace(handle=lambda *a: False)):
            for path, tipo in (('/favicon.ico', 'image/x-icon'), ('/pwa/favicon-32.png', 'image/png')):
                h = SimpleNamespace(path=path, _resp=Mock())
                do_get(h)
                self.assertEqual(h._resp.call_args.args[0], 200, path)
                self.assertEqual(h._resp.call_args.args[2], tipo)
        for pagina in ('index', 'admin', 'botpai', 'checkout', 'revenda'):
            self.assertIn('/pwa/favicon-32.png', Path(f'webapp_static/{pagina}.html').read_text(encoding='utf-8'))

    def test_child_post_route(self):
        do_post = self.handler('do_POST', dict(_api_antiga=None, json=json))
        corpo = json.dumps({'bot_id': 'X', 'segredo': 'bad', 'runner_id': 'r', 'acao': 'registrar', 'token': 'd' * 43}).encode()
        h = SimpleNamespace(path=pix_checkout.ROTA_FILHO, headers={'Content-Length': str(len(corpo))},
                            rfile=io.BytesIO(corpo), client_address=('127.0.0.1', 1), _resp=Mock())
        with patch.dict('sys.modules', whatsapp_api=SimpleNamespace(handle=lambda *a: False),
                        botpai_servidor=SimpleNamespace(licenca=lambda d: {'valido': False})):
            do_post(h)
        self.assertEqual(h._resp.call_args.args[0], 403)


if __name__ == '__main__':
    unittest.main()
