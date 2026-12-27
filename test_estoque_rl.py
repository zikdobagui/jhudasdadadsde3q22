"""API da RL STORE nos bots filhos: tudo simulado, sem rede e sem compra real."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import requests

import central
import estoque_rl
import test_botpai
from bot_pai import gerenciador

servidor = test_botpai.servidor
CHAVE = 'chave-rl-de-teste'


class LojaRL:
    """Imita a RL: cobra uma vez por pedido_id."""
    def __init__(self):
        self.saldo, self.estoque, self.pedidos, self.falhas, self.erro = 100.0, 5, {}, [], None

    def post(self, url, headers=None, json=None, **_):
        acao = url.rsplit('/', 1)[-1]
        r = lambda s, d: SimpleNamespace(status_code=s, json=lambda: d)
        if headers['X-Api-Key'] != CHAVE:
            return r(401, {'erro': 'chave inválida'})
        if acao == 'saldo':
            return r(200, {'saldo': self.saldo})
        if acao == 'catalogo':
            return r(200, {'produtos': [{'nome': '🎬 NETFLIX', 'custo': 27.0, 'estoque': self.estoque,
                                         'descricao': 'Tela', 'duracao': 30, 'categoria': 'conta'}]
                           if self.estoque else []})
        if self.erro:
            return r(*self.erro)
        falha = self.falhas.pop(0) if self.falhas else None
        if falha == 'antes':
            raise requests.ConnectionError()
        pedido, repetido = json['pedido_id'], json['pedido_id'] in self.pedidos
        if not repetido:
            self.saldo -= 27.0
            self.pedidos[pedido] = f'conta{len(self.pedidos) + 1}@x.com'
        if falha == 'depois':
            raise requests.Timeout()
        return r(200, {'entregues': [{'nome': '🎬 NETFLIX', 'email': self.pedidos[pedido], 'senha': 's',
                                      'descricao': 'Tela', 'duracao': 30, 'custo': 27.0, 'purchase_id': 'abc'}],
                       'aviso': '', 'saldo': self.saldo, 'repetido': repetido})


class CompraTests(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(pasta.name)
        os.makedirs('settings')
        with open('settings/credenciais.json', 'w', encoding='utf-8') as f:
            json.dump({'central_stock_api_url': 'https://rl.test', 'central_stock_api_key': CHAVE,
                       'stock_api_provider': 'rl', 'child_api_only': True, 'api-bot': 't', 'id_dono': 1,
                       'sale_price_markup_percent': 50}, f)
        self.loja = LojaRL()
        for p in (patch.object(estoque_rl.requests, 'post', self.loja.post), patch.object(estoque_rl.time, 'sleep'),
                  patch.object(estoque_rl, '_cache', {}), patch.object(estoque_rl, '_em_uso', set()),
                  patch.object(estoque_rl, '_avisos', {})):
            p.start()
            self.addCleanup(p.stop)
        self.cl = central.ControleLogins

    def pendentes(self):
        return estoque_rl._ler_pendentes()

    def test_vende_com_margem_e_nome_original(self):
        self.assertEqual(self.cl.pegar_servicos()[0], {'nome': '🎬 NETFLIX', 'valor': 40.5})
        nome, valor, email, senha, descricao, duracao = self.cl.pegar_primeiro_disponivel('🎬 netflix')
        self.assertEqual((nome, valor, email, senha, duracao), ('🎬 NETFLIX', 40.5, 'conta1@x.com', 's', 30))
        self.assertIn('abc', descricao)
        self.assertEqual((self.loja.saldo, self.pendentes()), (73.0, {}))

    def test_resposta_perdida_nao_paga_duas_vezes(self):
        self.loja.falhas = ['depois']
        self.assertEqual(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX')[2], 'conta1@x.com')
        self.assertEqual(self.loja.saldo, 73.0)

    def test_queda_longa_a_proxima_venda_recebe_o_login_ja_pago(self):
        self.loja.falhas = ['depois', 'antes']
        self.assertIsNone(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX'))
        self.assertEqual(len(self.pendentes()), 1)
        self.assertEqual(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX')[2], 'conta1@x.com')
        self.assertEqual((self.loja.saldo, self.pendentes()), (73.0, {}))
        self.assertEqual(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX')[2], 'conta2@x.com')

    def test_sem_saldo_os_produtos_continuam_na_loja(self):
        self.loja.saldo = 0
        self.assertEqual(self.cl.pegar_estoque('🎬 NETFLIX'), 5)
        self.assertEqual(self.cl.peek_primeiro_disponivel('🎬 NETFLIX')[1], 40.5)

    def test_estoque_ilimitado_nao_pesa_na_vitrine(self):
        self.loja.estoque = 10 ** 9
        self.assertEqual(len(self.cl.pegar_servicos()), 999)

    def test_sem_saldo_na_compra_avisa_o_dono(self):
        self.loja.erro = (402, {'erro': 'Saldo insuficiente. Faltam R$ 12,00.'})
        with patch.object(estoque_rl, 'avisar_dono') as aviso:
            self.assertIsNone(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX'))
        self.assertEqual(aviso.call_args.args[2].status, 402)
        self.assertEqual(self.pendentes(), {})

    def combinar(self, itens):
        with open('settings/credenciais.json', encoding='utf-8') as f:
            cred = json.load(f)
        cred.update(stock_api_provider='central_rl', stock_rl_key=CHAVE, central_stock_api_key='segredo-central')
        with open('settings/credenciais.json', 'w', encoding='utf-8') as f:
            json.dump(cred, f)
        self.reservas = []

        def get(url, headers=None, **_):
            self.assertEqual(headers['X-Stock-Key'], 'segredo-central')
            if itens is None:
                raise requests.ConnectionError()
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'stock': itens})

        def post(url, headers=None, json=None, **kw):
            if url.startswith(estoque_rl.URL):
                return self.loja.post(url, headers, json, **kw)
            self.assertEqual(headers['X-Stock-Key'], 'segredo-central')
            self.reservas.append(json['service'])
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {'access': {
                'nome': json['service'], 'valor': 10, 'email': 'central@x.com', 'senha': 's', 'duracao': 30}})
        for p in (patch.object(central.requests, 'get', get), patch.object(central.requests, 'post', post)):
            p.start()
            self.addCleanup(p.stop)

    def test_dois_estoques_cada_venda_sai_da_api_certa(self):
        self.combinar([{'name': 'HBO', 'price': 10, 'stock': 2}])
        self.assertEqual({s['nome'] for s in self.cl.pegar_servicos()}, {'HBO', '🎬 NETFLIX'})
        self.assertEqual(self.cl.pegar_primeiro_disponivel('HBO')[1:3], (15.0, 'central@x.com'))
        self.assertEqual((self.reservas, self.loja.saldo), (['HBO'], 100.0))
        self.assertEqual(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX')[1:3], (40.5, 'conta1@x.com'))
        self.assertEqual((self.reservas, self.loja.saldo), (['HBO'], 73.0))
        self.assertIsNone(self.cl.pegar_primeiro_disponivel('NAO EXISTE'))

    def test_dois_estoques_repetido_vende_o_mais_barato(self):
        itens = [{'name': '🎬 Netflix', 'price': 20, 'stock': 1}]
        self.combinar(itens)
        self.assertEqual(self.cl.pegar_servicos(), [{'nome': '🎬 Netflix', 'valor': 30.0}])
        self.cl.pegar_primeiro_disponivel('🎬 Netflix')
        self.assertEqual((self.reservas, self.loja.saldo), (['🎬 Netflix'], 100.0))
        itens[0]['stock'] = 0   # acabou o barato: aparece o da RL, com o preço dela
        self.assertEqual(self.cl.peek_primeiro_disponivel('🎬 Netflix')[1], 40.5)

    def test_dois_estoques_sem_saldo_na_rl_vende_pela_central(self):
        self.combinar([{'name': '🎬 Netflix', 'price': 30, 'stock': 1}, {'name': 'HBO', 'price': 10, 'stock': 1}])
        self.assertEqual(self.cl.peek_primeiro_disponivel('🎬 Netflix')[1], 40.5)
        self.loja.saldo = 0
        estoque_rl._cache.clear()
        self.assertEqual(self.cl.peek_primeiro_disponivel('🎬 Netflix')[1], 45.0)
        self.cl.pegar_primeiro_disponivel('🎬 Netflix')
        self.assertEqual((self.reservas, self.loja.saldo), (['🎬 Netflix'], 0))

    def test_dois_estoques_uma_api_fora_do_ar_nao_para_a_outra(self):
        self.combinar(None)
        self.assertEqual(self.cl.pegar_primeiro_disponivel('🎬 NETFLIX')[2], 'conta1@x.com')

    def test_nao_cadastra_login_na_rl(self):
        self.assertFalse(self.cl.add_login('X', 1, '', 'a', 'b', 30))


class PainelTests(test_botpai.ServidorTests):
    def setUp(self):
        super().setUp()
        p = patch.object(estoque_rl.requests, 'post', LojaRL().post)
        p.start()
        self.addCleanup(p.stop)

    def test_conecta_sem_expor_a_chave(self):
        bot = self.criar()
        with self.assertRaises(servidor.ErroBotPai):
            servidor.editar({**self.auth(bot), 'estoque_modo': 'rl'}, 'ip')
        with self.assertRaises(servidor.ErroBotPai):
            servidor.editar({**self.auth(bot), 'estoque_modo': 'rl', 'rl_chave': 'chave-errada'}, 'ip')
        info = servidor.editar({**self.auth(bot), 'estoque_modo': 'rl', 'rl_chave': CHAVE}, 'ip')
        self.assertEqual((info['estoque_modo'], info['rl_configurada']), ('rl', True))
        self.assertNotIn(CHAVE, json.dumps(info))
        self.assertEqual(servidor.estoque_testar(self.auth(bot), 'ip'), {'saldo': 100.0, 'produtos': 1})
        # salvar de novo sem digitar a chave mantém a que está guardada
        servidor.editar({**self.auth(bot), 'estoque_modo': 'rl', 'rl_chave': '', 'config': {'suporte': ''}}, 'ip')
        filho = servidor.runner_sync(self.runner, 'https://site.test')['bots'][0]
        self.assertEqual(filho['config']['rl_chave'], CHAVE)
        # os dois estoques juntos: o central reconhece o bot e a RL segue com a mesma chave
        servidor.editar({**self.auth(bot), 'estoque_modo': 'central_rl'}, 'ip')
        filho = servidor.runner_sync(self.runner, 'https://site.test')['bots'][0]
        self.assertEqual(servidor.dono_por_segredo(filho['segredo']), '123456789')
        # trocar o dono não entrega o saldo do antigo
        info = servidor.editar({**self.auth(bot), 'dono_id': '987654321', 'estoque_modo': 'central_rl'}, 'ip')
        self.assertEqual((info['estoque_modo'], info['rl_configurada']), ('central', False))

    def test_equipe_nao_mexe_na_chave(self):
        perms = {'store', 'overview'}
        self.assertFalse(servidor._permitido_membro('editar', {'rl_chave': 'x'}, perms))
        self.assertFalse(servidor._permitido_membro('estoque-testar', {}, perms))


# Só os testes novos: os herdados já rodam em test_botpai.py.
for _nome in dir(test_botpai.ServidorTests):
    if _nome.startswith('test_'):
        setattr(PainelTests, _nome, None)


class GerenciadorTests(unittest.TestCase):
    def test_filho_recebe_a_api_certa(self):
        with tempfile.TemporaryDirectory() as pasta, patch.object(gerenciador, 'RUNTIME', gerenciador.Path(pasta)):
            bot = {'id': 'BF-AABBCCDD', 'token': '222222222:' + 'b' * 35, 'username': 'x_bot', 'dono_id': '123456789',
                   'nome_loja': 'Loja', 'estoque_modo': 'rl', 'segredo': 's' * 32, 'versao': 1,
                   'config': {'rl_chave': CHAVE}}
            path = gerenciador.preparar(bot, 'https://site.test', 'runner-A-123456789')
            cred = json.loads((path / 'settings/credenciais.json').read_text(encoding='utf-8'))
            self.assertEqual((cred['stock_api_provider'], cred['central_stock_api_key'], cred['child_api_only']),
                             ('rl', CHAVE, True))
            self.assertTrue((path / 'estoque_rl.py').exists())
            gerenciador.preparar({**bot, 'estoque_modo': 'central_rl'}, 'https://site.test', 'runner-A-123456789')
            cred = json.loads((path / 'settings/credenciais.json').read_text(encoding='utf-8'))
            self.assertEqual((cred['stock_api_provider'], cred['central_stock_api_url'], cred['central_stock_api_key'],
                              cred['stock_rl_key']), ('central_rl', 'https://site.test', 's' * 32, CHAVE))
            gerenciador.preparar({**bot, 'estoque_modo': 'proprio'}, 'https://site.test', 'runner-A-123456789')
            cred = json.loads((path / 'settings/credenciais.json').read_text(encoding='utf-8'))
            self.assertEqual((cred['stock_api_provider'], cred['central_stock_api_key'], cred['stock_rl_key'],
                              cred['child_api_only']), ('', '', '', False))


if __name__ == '__main__':
    unittest.main()
