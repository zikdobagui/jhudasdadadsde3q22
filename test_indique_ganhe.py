"""A tela Indique e Ganhe mostra o link mesmo com a comissão desligada (bot filho)."""
import ast
import html
from pathlib import Path
from types import SimpleNamespace
import unittest
import urllib.parse
from unittest.mock import Mock


class IndiqueGanheTests(unittest.TestCase):
    def carregar(self, ativo, comissao, filho):
        tree = ast.parse(Path(__file__).with_name('bot.py').read_text(encoding='utf-8-sig'))
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'mostrar_indique_ganhe']
        self.enviado = {}
        afiliados = SimpleNamespace(status_afiliado=lambda: ativo, calcular_comissao=lambda v: comissao,
                                    descricao_comissao=lambda: '10% do valor de cada recarga aprovada')
        api = SimpleNamespace(AfiliadosInfo=afiliados,
                              CredentialsChange=SimpleNamespace(user_bot=lambda: 'loja_filha_bot'),
                              InfoUser=SimpleNamespace(quantidade_afiliados=lambda uid: 3))
        Botao = lambda texto, **kw: SimpleNamespace(text=texto, **kw)
        class Markup:
            def __init__(self):
                self.linhas = []
            def row(self, *b):
                self.linhas.append(b)
        env = {'api': api, 'html': html, 'urllib': urllib, 'BOTPAI_FILHO': filho,
               'InlineKeyboardMarkup': Markup, 'InlineKeyboardButton': Botao,
               'total_comissao_indicacao': lambda uid: 12.5,
               'botao_area_revenda': lambda: Botao('🛍️ ÁREA DE REVENDA'),
               'exibir_texto_no_callback': lambda call, texto, markup, **kw: self.enviado.update(texto=texto, markup=markup)}
        exec(compile(ast.Module(body=funcs, type_ignores=[]), 'bot.py', 'exec'), env)
        env['mostrar_indique_ganhe'](SimpleNamespace(from_user=SimpleNamespace(id=777)))
        return self.enviado['texto'], [b.text for linha in self.enviado['markup'].linhas for b in linha]

    def test_filho_com_comissao_desligada_mantem_link(self):
        texto, botoes = self.carregar(ativo=False, comissao=0, filho=True)
        self.assertIn('https://t.me/loja_filha_bot?start=777', texto)
        self.assertIn('📤 Compartilhar meu link', botoes)
        self.assertNotIn('🛍️ ÁREA DE REVENDA', botoes)

    def test_principal_ativo_mostra_comissao_e_revenda(self):
        texto, botoes = self.carregar(ativo=True, comissao=10, filho=False)
        self.assertIn('10% do valor', texto)
        self.assertIn('🛍️ ÁREA DE REVENDA', botoes)


if __name__ == '__main__':
    unittest.main()
