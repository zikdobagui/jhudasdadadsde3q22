"""HTTP local: somente administradores podem editar as promoções automáticas."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from http.server import ThreadingHTTPServer

import requests
import admin_painel
import webapp


class PromocoesHttpTests(unittest.TestCase):
    def setUp(self):
        import promocoes_automaticas as motor
        self.motor = motor
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for nome, valor in (('CONFIG_PATH', root/'config.json'), ('DB_PATH', root/'estado.db'),
                            ('USERS_DIR', root/'users')):
            p = patch.object(motor, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        def auth(init, token):
            if token not in ('admin-teste', 'cliente-teste'):
                raise webapp.Erro('Faça login.', 401)
            return SimpleNamespace(id=1 if token == 'admin-teste' else 2, nome='Teste')
        for p in (patch.object(webapp, '_auth', side_effect=auth),
                  patch.object(webapp, '_cfg', return_value={}),
                  patch.object(admin_painel, 'eh_admin', side_effect=lambda g, cfg, u: u.id == 1),
                  patch.object(admin_painel, '_registrar'),
                  patch('whatsapp_api.handle', return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), webapp._H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.fechar)
        self.url = f'http://127.0.0.1:{self.server.server_port}/api/admin/promocoes/'

    def fechar(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def post(self, rota, token='', **dados):
        return requests.post(self.url + rota, json={'token': token, **dados}, timeout=5)

    def test_sem_sessao_ou_sem_admin_nao_pode_ativar(self):
        for token, status in (('', 401), ('cliente-teste', 403)):
            for rota in ('estado', 'salvar'):
                with self.subTest(token=token, rota=rota):
                    r = self.post(rota, token, ativo=True)
                    self.assertEqual(r.status_code, status, r.text)
        self.assertFalse(Path(self.motor.CONFIG_PATH).exists())

    def test_admin_pode_editar_sem_enviar_mensagem(self):
        estado = self.post('estado', 'admin-teste')
        self.assertEqual(estado.status_code, 200, estado.text)
        self.assertFalse(estado.json()['config']['ativo'])
        cfg = {**estado.json()['config'], 'ativo': True, 'texto': '✨ Olá, {nome}! Confira as novidades.'}
        r = self.post('salvar', 'admin-teste', **cfg)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()['config']['ativo'])
        self.assertEqual(r.json()['config']['texto'], cfg['texto'])
        self.assertEqual(r.json()['status']['enviados_hoje'], 0)
        admin_painel._registrar.assert_called()
        off = self.post('salvar', 'admin-teste', **{**cfg, 'ativo': False})
        self.assertEqual(off.status_code, 200, off.text)
        self.assertFalse(off.json()['config']['ativo'])

    def test_api_rejeita_limites_que_causariam_flood(self):
        r = self.post('estado', 'admin-teste')
        cfg = r.json()['config']
        for invalido in ({'intervalo_min_minutos': 0}, {'intervalo_cliente_horas': 1},
                         {'limite_diario': 10000}, {'ativo': 'false'}, {'texto': 'x' * 1501}):
            with self.subTest(invalido=invalido):
                resposta = self.post('salvar', 'admin-teste', **{**cfg, **invalido})
                self.assertEqual(resposta.status_code, 400, resposta.text)


if __name__ == '__main__':
    unittest.main()
