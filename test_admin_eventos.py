import json
import sys
import types
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import admin_painel


class _ErroEvento(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


def _modulo_falso():
    m = types.ModuleType('eventos_loja')
    m.ErroEvento = _ErroEvento
    m.estado = Mock(return_value={'config': {'natal_ativo': True}, 'natal': {}, 'caixa': {}, 'sac': {}})
    m.acao = Mock(return_value={'ok': True, 'entregue': None})
    return m


class AdminEventosTests(unittest.TestCase):
    def setUp(self):
        self.ev = _modulo_falso()
        p = patch.dict(sys.modules, {'eventos_loja': self.ev})
        p.start()
        self.addCleanup(p.stop)
        r = patch.object(admin_painel, '_registrar')
        self.registrar = r.start()
        self.addCleanup(r.stop)
        self.user = SimpleNamespace(id=42, nome='Admin')

    def chamar(self, rota, d=None):
        return admin_painel.tratar({}, {}, 10**13, '/api/admin/' + rota, d or {}, self.user)

    def test_estado_repassa_snapshot(self):
        self.assertEqual(self.chamar('eventos/estado')['config'], {'natal_ativo': True})
        self.ev.estado.assert_called_once_with()

    def test_acao_repassa_nome_dados_e_autor_e_registra(self):
        dados = {'id': 7, 'decisao': 'aprovar', 'mensagem': 'Feliz Natal',
                 'premio': {'tipo': 'saldo', 'valor': 10}}
        r = self.chamar('eventos/acao', {'token': 'x', 'acao': 'natal_responder', 'dados': dados})
        self.assertEqual(r, {'ok': True, 'entregue': None})
        args, kw = self.ev.acao.call_args
        self.assertEqual(args, ('natal_responder', dados))
        self.assertEqual(kw, {'autor': 'painel:42'})
        u, nome, detalhe = self.registrar.call_args.args
        self.assertIs(u, self.user)
        self.assertEqual(nome, 'evento_natal_responder')
        self.assertIn('id=7', detalhe)
        self.assertIn('premio=saldo', detalhe)
        self.assertNotIn('Feliz Natal', detalhe)

    def test_log_nao_grava_linhas_de_produto(self):
        linhas = '\n'.join(f'user{i}@x.com:senha{i}' for i in range(500))
        self.chamar('eventos/acao', {'acao': 'premio_salvar', 'dados': {'tipo': 'produto', 'titulo': 'Netflix', 'texto': linhas}})
        detalhe = self.registrar.call_args.args[2]
        self.assertNotIn('senha', detalhe)
        self.assertLessEqual(len(detalhe), 200)
        self.assertEqual(self.ev.acao.call_args.args[1]['texto'], linhas)

    def test_dados_ausentes_viram_dict_vazio(self):
        self.chamar('eventos/acao', {'acao': 'config'})
        self.assertEqual(self.ev.acao.call_args.args, ('config', {}))

    def test_erro_evento_vira_erro_admin_com_mesmo_status(self):
        self.ev.acao.side_effect = _ErroEvento('Já tem um envio em andamento.', 409)
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            self.chamar('eventos/acao', {'acao': 'caixa_enviar', 'dados': {'alvo': 'todos'}})
        self.assertEqual((cm.exception.msg, cm.exception.status), ('Já tem um envio em andamento.', 409))
        self.registrar.assert_not_called()
        self.ev.estado.side_effect = _ErroEvento('Falhou.')
        with self.assertRaises(admin_painel.ErroAdmin) as cm:
            self.chamar('eventos/estado')
        self.assertEqual((cm.exception.msg, cm.exception.status), ('Falhou.', 400))

    def test_entrada_invalida(self):
        for corpo in ({}, {'acao': 5}, {'acao': ''}, {'acao': 'Config'}, {'acao': '../x'}, {'acao': 'a' * 41},
                      {'acao': 'config', 'dados': []}, {'acao': 'config', 'dados': 'x'}, {'acao': 'config', 'dados': 3}):
            with self.subTest(corpo=corpo):
                with self.assertRaises(admin_painel.ErroAdmin) as cm:
                    self.chamar('eventos/acao', corpo)
                self.assertEqual(cm.exception.status, 400)
        self.ev.acao.assert_not_called()
        self.registrar.assert_not_called()

    def test_modulo_ausente_responde_404(self):
        with patch.dict(sys.modules, {'eventos_loja': None}):
            with self.assertRaises(admin_painel.ErroAdmin) as cm:
                self.chamar('eventos/estado')
        self.assertEqual(cm.exception.status, 404)


class LimiteCorpoTests(unittest.TestCase):
    """O cadastro de prêmio 'produto' pode ter muitas linhas: a rota eventos/acao aceita corpos maiores."""

    def post(self, rota, corpo):
        import webapp
        h = object.__new__(webapp._H)
        h.path = rota
        h.headers = {'Content-Length': str(len(corpo))}
        h.rfile = BytesIO(corpo)
        h.client_address = ('127.0.0.1', 0)
        h._resp = Mock()
        with patch('whatsapp_api.handle', return_value=False), \
             patch.object(webapp, '_auth', return_value=SimpleNamespace(id=123)), \
             patch('admin_painel.eh_admin', return_value=False):
            h.do_POST()
        return h._resp.call_args.args[0]

    def test_corpo_de_100kb(self):
        corpo = json.dumps({'acao': 'premio_salvar', 'dados': {'tipo': 'produto', 'texto': 'x' * 100_000}}).encode()
        self.assertEqual(self.post('/api/admin/eventos/acao', corpo), 403)   # passou do limite de tamanho
        self.assertEqual(self.post('/api/admin/gifts/criar', corpo), 413)


if __name__ == '__main__':
    unittest.main()
