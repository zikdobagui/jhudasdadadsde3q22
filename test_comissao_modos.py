"""Testa cálculo e crédito sem importar/iniciar o bot nem ler tokens reais."""
import ast
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class ComissaoTests(unittest.TestCase):
    def setUp(self):
        self.config = {'pontos_by_indicate_buy': 10, 'afiliados': 'on'}
        tree = ast.parse(Path('central.py').read_text(encoding='utf-8-sig'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'AfiliadosInfo')
        env = {'json': json, 'open_utf8': lambda *a: StringIO(json.dumps(self.config)),
               '_save_credentials_data': lambda d: self.config.update(d)}
        exec(compile(ast.Module(body=[cls], type_ignores=[]), 'central.py', 'exec'), env)
        self.api = env['AfiliadosInfo']

    def test_percentual_existente_preservado(self):
        self.assertEqual(self.api.calcular_comissao(50), 5)
        self.assertEqual(self.api.regra_comissao()['modo'], 'percentual')

    def test_fixo_independe_do_valor_da_recarga(self):
        self.api.configurar_comissao('fixo', '2,50')
        self.assertEqual(self.api.calcular_comissao(10), 2.5)
        self.assertEqual(self.api.calcular_comissao(100), 2.5)
        self.assertIn('R$ 2.50', self.api.descricao_comissao())

    def test_alternar_para_percentual(self):
        self.api.configurar_comissao('fixo', 3)
        self.api.mudar_pontos_por_recarga(20)
        self.assertEqual(self.api.calcular_comissao(50), 10)

    def test_arredondamento_monetario_e_recarga_invalida(self):
        self.api.configurar_comissao('percentual', 10)
        self.assertEqual(self.api.calcular_comissao('10.05'), 1.01)
        for valor in (0, -10, 'NaN', 'Infinity'):
            self.assertEqual(self.api.calcular_comissao(valor), 0)

    def test_valores_invalidos_nao_alteram_configuracao(self):
        for modo, valor in [('percentual', 101), ('fixo', -1), ('fixo', 'NaN'),
                            ('percentual', 'Infinity'), ('outro', 10)]:
            with self.subTest(modo=modo, valor=valor), self.assertRaises(ValueError):
                self.api.configurar_comissao(modo, valor)
        self.assertNotIn('modo_comissao_afiliado', self.config)

    def test_credito_usa_regra_fixa_ou_percentual(self):
        tree = ast.parse(Path('bot.py').read_text(encoding='utf-8-sig'))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'pagar_comissao_afiliado')
        for modo, valor, esperado in [('fixo', 2.5, 2.5), ('percentual', 20, 10)]:
            self.api.configurar_comissao(modo, valor)
            usuarios = {1: {'afiliado_por': 2}, 2: {'saldo': 0, 'pontos_indicado': 0}}
            db = SimpleNamespace(load_user_data=lambda uid: usuarios.get(uid),
                                 save_user_data=lambda uid, d: usuarios.update({uid: d}))
            env = {'database': db, 'api': SimpleNamespace(AfiliadosInfo=self.api), 'bot': Mock()}
            exec(compile(ast.Module(body=[fn], type_ignores=[]), 'bot.py', 'exec'), env)
            self.assertEqual(env['pagar_comissao_afiliado'](1, 50), esperado)
            self.assertEqual(usuarios[2]['saldo'], esperado)
            self.assertEqual(usuarios[2]['pontos_indicado'], esperado)

    def test_usuario_comum_nao_altera_comissao(self):
        tree = ast.parse(Path('bot.py').read_text(encoding='utf-8-sig'))
        fns = [n for n in tree.body if isinstance(n, ast.FunctionDef)
               and n.name in ('pontos_por_recarga', 'comissao_fixa_afiliado')]
        env = {'is_owner_or_admin': lambda uid: False, 'api': Mock(), 'bot': Mock()}
        exec(compile(ast.Module(body=fns, type_ignores=[]), 'bot.py', 'exec'), env)
        for fn in fns:
            env[fn.name](SimpleNamespace(from_user=SimpleNamespace(id=123), text='99'))
        self.assertEqual(env['api'].mock_calls, [])

    def test_perfil_site_exibe_regra_real_do_bot(self):
        tree = ast.parse(Path('webapp.py').read_text(encoding='utf-8-sig'))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_indicacoes')
        env = {'G': {'database': Mock(), 'api': SimpleNamespace(AfiliadosInfo=self.api,
                CredentialsChange=SimpleNamespace(user_bot=lambda: 'teste_bot'))}}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), 'webapp.py', 'exec'), env)
        self.api.configurar_comissao('fixo', 2.5)
        perfil = env['_indicacoes'](SimpleNamespace(id=123), {'pontos_indicado': 5})
        self.assertEqual(perfil['modo'], 'fixo')
        self.assertEqual(perfil['ganho'], 5)
        self.assertIn('por recarga aprovada', perfil['descricao'])


if __name__ == '__main__':
    unittest.main()
