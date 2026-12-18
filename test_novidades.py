# -*- coding: utf-8 -*-
import os
import tempfile
import unittest

import novidades


class TestNovidades(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory()
        self.original = novidades.ARQ_ESTADO
        novidades.ARQ_ESTADO = os.path.join(self.pasta.name, 'database', 'novidades_avisadas.json')

    def tearDown(self):
        novidades.ARQ_ESTADO = self.original
        self.pasta.cleanup()

    def test_avisa_uma_vez_so(self):
        enviados = []
        self.assertEqual(novidades.avisar_admins(lambda c, t: enviados.append((c, t)), [1, 2]), 2)
        self.assertIn('Bot atualizado', enviados[0][1])
        self.assertEqual(novidades.avisar_admins(lambda c, t: enviados.append((c, t)), [1, 2]), 0)
        self.assertEqual(len(enviados), 2)

    def test_nao_marca_se_ninguem_recebeu(self):
        def falha(c, t):
            raise RuntimeError('bloqueado')
        self.assertEqual(novidades.avisar_admins(falha, [1]), 0)
        self.assertTrue(novidades.pendentes())

    def test_ids_unicos_tipos_validos_e_tamanho(self):
        ids = [n['id'] for n in novidades.NOVIDADES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(n['tipo'] in novidades.TITULOS for n in novidades.NOVIDADES))
        self.assertLess(len(novidades.montar_texto(novidades.NOVIDADES)), 4000)


if __name__ == '__main__':
    unittest.main()
