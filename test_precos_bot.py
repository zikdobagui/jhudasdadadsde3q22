"""Catálogo e preços de cada bot filho: regra geral, preço próprio e isolamento entre bots."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import botpai_filho_sync as filho_sync
import botpai_servidor as servidor
import central
from test_botpai_clientes import Base

CL = central.ControleLogins


class PrecosTests(unittest.TestCase):
    def setUp(self):
        self.inicio = os.getcwd()
        self.itens = [{'nome': 'NETFLIX', 'valor': 10, 'stock': 2}, {'nome': 'HBO', 'valor': 20, 'stock': 1}]
        p = patch.object(CL, '_central_get_stock', lambda config: self.itens)
        p.start()
        self.addCleanup(p.stop)
        self.bots = [self.pasta(), self.pasta()]
        os.chdir(self.bots[0])

    def pasta(self, **cred):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.addCleanup(os.chdir, self.inicio)   # roda antes: o Windows não apaga a pasta em uso
        for sub in ('settings', 'database'):
            os.makedirs(os.path.join(pasta.name, sub))
        with open(os.path.join(pasta.name, 'settings/credenciais.json'), 'w', encoding='utf-8') as f:
            json.dump(cred or {'central_stock_api_url': 'https://c.test', 'central_stock_api_key': 'k',
                               'child_api_only': True, 'sale_price_markup_percent': 20}, f)
        return pasta.name

    def precos(self):
        return {i['nome']: i['preco'] for i in CL.catalogo_precos()['itens']}

    def vitrine(self):
        return {s['nome']: s['valor'] for s in CL.pegar_servicos()}

    def test_margem_antiga_continua_ate_salvar_outra(self):
        self.assertEqual(CL.catalogo_precos()['regra'], {'modo': 'percentual', 'valor': 20.0})
        self.assertEqual(self.precos(), {'NETFLIX': 12, 'HBO': 24})
        CL.salvar_regra_de_preco('acrescimo', 70)
        self.assertEqual(self.precos(), {'NETFLIX': 80, 'HBO': 90})
        self.assertEqual(self.vitrine(), self.precos())   # o cliente paga o que o painel mostra

    def test_um_bot_nao_muda_o_preco_do_outro(self):
        CL.salvar_regra_de_preco('acrescimo', 70)
        CL.salvar_preco_do_produto('HBO', 'fixo', 55)
        os.chdir(self.bots[1])
        self.assertEqual(self.precos(), {'NETFLIX': 12, 'HBO': 24})
        os.chdir(self.bots[0])
        self.assertEqual(self.precos(), {'NETFLIX': 80, 'HBO': 55})

    def test_preco_proprio_vence_a_regra_e_pode_voltar(self):
        CL.salvar_preco_do_produto('NETFLIX', 'percentual', 100)
        CL.salvar_regra_de_preco('percentual', 50)
        self.assertEqual(self.precos(), {'NETFLIX': 20, 'HBO': 30})
        CL.salvar_preco_do_produto('NETFLIX', 'regra')
        self.assertEqual(self.precos()['NETFLIX'], 15)
        CL.salvar_preco_do_produto('NETFLIX', 'fixo', 99)
        CL.mudar_valor_por_nome('HBO', 33)   # menu "Preços de Venda" do próprio bot
        self.assertEqual(self.precos(), {'NETFLIX': 99, 'HBO': 33})
        CL.salvar_regra_de_preco('percentual', 50, substituir=True)
        self.assertEqual(self.precos(), {'NETFLIX': 15, 'HBO': 30})

    def test_custo_maior_que_o_preco_fixo_nao_vende_com_prejuizo(self):
        CL.salvar_preco_do_produto('NETFLIX', 'fixo', 15)
        self.itens[0]['valor'] = 18
        self.assertEqual(self.vitrine()['NETFLIX'], 18)

    def test_recusa_valores_ruins_sem_mudar_nada(self):
        for modo, valor in (('fixo', 9.99), ('fixo', 'nan'), ('fixo', -1), ('percentual', 10001), ('outro', 5)):
            with self.subTest(modo=modo, valor=valor), self.assertRaises(ValueError):
                CL.salvar_preco_do_produto('NETFLIX', modo, valor)
        with self.assertRaises(ValueError):
            CL.salvar_preco_do_produto('NAO EXISTE', 'fixo', 50)
        with self.assertRaises(ValueError):
            CL.salvar_regra_de_preco('fixo', 50)
        self.assertEqual(self.precos(), {'NETFLIX': 12, 'HBO': 24})

    def test_estoque_proprio_muda_o_preco_do_produto(self):
        os.chdir(self.pasta(child_api_only=False))
        with open('database/acessos.json', 'w', encoding='utf-8') as f:
            json.dump({'acessos': [{'nome': 'SPOTIFY', 'valor': 5, 'email': 'e', 'senha': 's', 'descricao': '',
                                    'duracao': 30}] * 2}, f)
        CL.salvar_preco_do_produto('SPOTIFY', 'fixo', 8)
        item = CL.catalogo_precos()['itens'][0]
        self.assertEqual((item['preco'], item['estoque'], item['custo']), (8, 2, None))
        self.assertNotIn('senha', item)
        with self.assertRaises(ValueError):
            CL.salvar_regra_de_preco('percentual', 10)

    def sinc(self):
        lic = {'api_url': 'https://site.test', 'bot_id': 'B', 'segredo': 's', 'runner_id': 'r'}
        return filho_sync.Sincronizador(Mock(), lic, database=SimpleNamespace(), api=central, post=Mock(),
                                        eventos=SimpleNamespace(estado=lambda limite=200: {'config': {}}))

    def test_painel_salva_e_recebe_o_preco_novo(self):
        sinc = self.sinc()
        self.assertEqual(json.loads(sinc._retrato_eventos(1000)[0])['precos']['itens'][0]['preco'], 12)
        sinc.executar({'id': 1, 'tipo': 'evento', 'dados': {'acao': 'preco_salvar', 'dados': {
            'nome': 'NETFLIX', 'modo': 'fixo', 'valor': 30}}})
        sinc.executar({'id': 2, 'tipo': 'evento', 'dados': {'acao': 'preco_salvar', 'dados': {
            'nome': 'NETFLIX', 'modo': 'fixo', 'valor': 1}}})
        self.assertEqual([r['status'] for r in sinc.resultados], ['feito', 'erro'])
        self.assertIn('custo', sinc.resultados[1]['resultado']['erro'])
        self.assertEqual(json.loads(sinc._retrato_eventos(1001)[0])['precos']['itens'][0]['preco'], 30)

    def test_estoque_fora_do_ar_mantem_a_ultima_lista(self):
        sinc = self.sinc()
        sinc._precos_painel(1000)
        with patch.object(CL, '_central_get_stock', side_effect=OSError('segredo')):
            precos = sinc._precos_painel(2000)
        self.assertEqual(len(precos['itens']), 2)
        self.assertNotIn('segredo', precos['erro'])
        self.assertNotIn('erro', sinc._precos_painel(3000))


class ServidorPrecosTests(Base):
    def test_valida_resume_e_entrega_ao_bot(self):
        bot = self.criar()

        def manda(acao, dados):
            return servidor.comando({**self.auth(bot), 'tipo': 'evento', 'acao': acao, 'dados': dados}, 'ip')['comando']
        for acao, dados in (('preco_regra', {'modo': 'fixo', 'valor': 1}), ('preco_regra', {'modo': 'percentual', 'valor': 'nan'}),
                            ('preco_salvar', {'nome': '', 'modo': 'fixo', 'valor': 1}), ('preco_salvar', {'modo': 'regra'}),
                            ('preco_salvar', {'nome': 'X', 'modo': 'fixo', 'valor': None})):
            with self.subTest(dados=dados), self.assertRaises(servidor.ErroBotPai):
                manda(acao, dados)
        self.assertEqual(manda('preco_regra', {'modo': 'acrescimo', 'valor': '70,00'})['resumo'],
                         'Preços: regra geral de R$ 70,00 por produto')
        self.assertEqual(manda('preco_salvar', {'nome': 'HBO', 'modo': 'percentual', 'valor': 20, 'x': 1})['resumo'],
                         'Preço de HBO: 20% sobre o custo')
        self.assertEqual(manda('preco_salvar', {'nome': 'HBO', 'modo': 'regra'})['resumo'],
                         'Preço de HBO: seguir a regra geral')
        entregues = [c['dados']['dados'] for c in servidor.filho_sync(self.filho(bot))['comandos']]
        self.assertEqual(entregues[:2], [{'modo': 'acrescimo', 'valor': 70.0, 'substituir': False},
                                         {'modo': 'percentual', 'valor': 20.0, 'nome': 'HBO'}])

    def test_equipe_precisa_da_permissao_da_loja(self):
        for acao in ('preco_regra', 'preco_salvar'):
            d = {'tipo': 'evento', 'acao': acao}
            self.assertTrue(servidor._permitido_membro('comando', d, {'store'}))
            self.assertFalse(servidor._permitido_membro('comando', d, {'natal', 'sac', 'promo'}))
        r = servidor._filtrar_para_membro('eventos', {'eventos': {'precos': {}, 'sac': {}}, 'comandos': []},
                                          {'permissoes': {'sac'}})
        self.assertEqual(r['eventos'], {'sac': {}})


if __name__ == '__main__':
    unittest.main()
