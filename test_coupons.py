# -*- coding: utf-8 -*-
import os
import sqlite3
import tempfile
import threading
import time
import unittest

import coupons


class TestCupons(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.TemporaryDirectory()
        self.arq_original = coupons.ARQ
        coupons.ARQ = os.path.join(self.pasta.name, 'coupons.db')

    def tearDown(self):
        coupons.ARQ = self.arq_original
        self.pasta.cleanup()

    def test_fixo(self):
        coupons.criar_cupom('fixo10', 10)
        v = coupons.validar_cupom('FIXO10', 1, 50)
        self.assertTrue(v['valido'])
        self.assertEqual(v['desconto'], 10.0)
        self.assertEqual(coupons.validar_cupom('FIXO10', 1, 4)['desconto'], 4.0)
        self.assertEqual(coupons.validar_cupom('FIXO10', 1)['desconto'], 0.0)

    def test_percentual_com_teto(self):
        coupons.criar_cupom('PCT20', 20, percentual=True, valor_maximo=15)
        self.assertEqual(coupons.validar_cupom('PCT20', 1, 50)['desconto'], 10.0)
        self.assertEqual(coupons.validar_cupom('PCT20', 1, 200)['desconto'], 15.0)
        with self.assertRaises(ValueError):
            coupons.criar_cupom('PCT200', 200, percentual=True)

    def test_codigo_invalido_e_duplicado(self):
        for codigo in ('AB', 'tem espaço', 'X' * 41):
            with self.assertRaises(ValueError):
                coupons.criar_cupom(codigo, 5)
        coupons.criar_cupom('UNICO', 5)
        with self.assertRaises(ValueError):
            coupons.criar_cupom('unico', 5)

    def test_limite_por_cliente(self):
        coupons.criar_cupom('UMAVEZ', 5, usos_por_cliente=1)
        self.assertEqual(coupons.resgatar_cupom('UMAVEZ', 1, 30, 'a'), 5.0)
        self.assertFalse(coupons.validar_cupom('UMAVEZ', 1, 30)['valido'])
        with self.assertRaises(ValueError):
            coupons.resgatar_cupom('UMAVEZ', 1, 30, 'b')
        self.assertEqual(coupons.resgatar_cupom('UMAVEZ', 2, 30, 'c'), 5.0)

    def test_limite_total(self):
        coupons.criar_cupom('DOIS', 5, usos_maximos=2, usos_por_cliente=None)
        coupons.resgatar_cupom('DOIS', 1, 30, 'a')
        coupons.resgatar_cupom('DOIS', 1, 30, 'b')
        v = coupons.validar_cupom('DOIS', 3, 30)
        self.assertFalse(v['valido'])
        self.assertIn('esgotou', v['mensagem'])

    def test_expirado_e_desativado(self):
        coupons.criar_cupom('VELHO', 5)
        c = sqlite3.connect(coupons.ARQ)
        c.execute('UPDATE coupons SET vencimento=? WHERE codigo=?', (int(time.time()) - 1, 'VELHO'))
        c.commit()
        c.close()
        self.assertIn('expirou', coupons.validar_cupom('VELHO', 1, 30)['mensagem'])
        coupons.criar_cupom('OFF', 5)
        self.assertTrue(coupons.desativar_cupom('off'))
        self.assertFalse(coupons.validar_cupom('OFF', 1, 30)['valido'])
        self.assertEqual([c['codigo'] for c in coupons.listar_cupons()], ['VELHO'])
        self.assertEqual(len(coupons.listar_cupons(incluir_inativos=True)), 2)

    def test_resgate_concorrente(self):
        coupons.criar_cupom('CORRIDA', 5, usos_maximos=3, usos_por_cliente=None)
        ok, erros = [], []

        def tentar(i):
            try:
                ok.append(coupons.resgatar_cupom('CORRIDA', i, 30, f'ref{i}'))
            except ValueError:
                erros.append(i)

        threads = [threading.Thread(target=tentar, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(ok), 3)
        self.assertEqual(len(erros), 17)
        self.assertEqual(coupons.listar_cupons()[0]['usos'], 3)

    def test_estorno(self):
        coupons.criar_cupom('VOLTA', 5)
        coupons.resgatar_cupom('VOLTA', 1, 30, 'compra1')
        self.assertFalse(coupons.validar_cupom('VOLTA', 1, 30)['valido'])
        self.assertTrue(coupons.estornar_cupom('compra1'))
        self.assertFalse(coupons.estornar_cupom('compra1'))
        self.assertTrue(coupons.validar_cupom('VOLTA', 1, 30)['valido'])

    def test_migra_esquema_antigo(self):
        c = sqlite3.connect(coupons.ARQ)
        c.execute('CREATE TABLE coupons (id INTEGER PRIMARY KEY, codigo TEXT UNIQUE, descricao TEXT, '
                  'valor_desconto REAL, desconto_percentual INTEGER, valor_maximo REAL, usos_maximos INTEGER, '
                  'usos_atuais INTEGER, user_id_original INTEGER, ativo INTEGER, criado_em INTEGER, vencimento INTEGER)')
        c.execute("INSERT INTO coupons (codigo, valor_desconto, desconto_percentual, ativo) VALUES ('ANTIGO', 7, 0, 1)")
        c.commit()
        c.close()
        self.assertEqual(coupons.validar_cupom('ANTIGO', 1, 30)['desconto'], 7.0)


if __name__ == '__main__':
    unittest.main()
