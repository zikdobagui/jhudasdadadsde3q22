# -*- coding: utf-8 -*-
"""A pasta montada para um bot filho precisa levar as páginas da loja web."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('gerenciador_teste', RAIZ / 'bot_pai' / 'gerenciador.py')
gerenciador = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gerenciador)


class PastaDoFilhoTemLojaWeb(unittest.TestCase):
    def test_copia_paginas_da_loja_e_nao_os_paineis(self):
        with tempfile.TemporaryDirectory() as tmp:
            pasta = Path(tmp)
            gerenciador._copiar_codigo(pasta, 123)
            loja = pasta / 'webapp_static'
            self.assertTrue((pasta / 'webapp.py').is_file())
            for nome in ('index.html', 'checkout.html', 'pwa/sw.js', 'pwa/manifest.webmanifest', 'pwa/logo-96.png'):
                self.assertTrue((loja / nome).is_file(), nome)
            for nome in ('admin.html', 'botpai.html', 'revenda.html'):
                self.assertFalse((loja / nome).exists(), nome)
            self.assertNotIn('RAMON STORE', (loja / 'index.html').read_text(encoding='utf-8'))
            self.assertEqual((loja / 'pwa' / 'logo-96.png').read_bytes(),
                             (RAIZ / 'webapp_static' / 'pwa' / 'logo-96.png').read_bytes())


if __name__ == '__main__':
    unittest.main()
