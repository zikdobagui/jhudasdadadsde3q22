"""Loja filha no estoque central: mesmo modelo e descrição do bot principal, sem a imagem."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import api_catalogo
import central

MODELO_PRINCIPAL = ('Prévia atual:\n<a href="https://exemplo.test/logo.gif"> </a><b>FINALIZAR COMPRA</b>\n'
                    'SERVIÇO: {nome_servico}\nPREÇO: R${valor}\n📄 <b>Descrição:</b>\n{descricao}\n'
                    'Duração: {duracao}')


class ModeloCentralTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = self.tmp.name
        for pasta in ('textos', 'database', 'settings'):
            os.makedirs(os.path.join(base, pasta))
        with open(os.path.join(base, 'textos', 'exibir_servico.txt'), 'w', encoding='utf-8') as f:
            f.write(MODELO_PRINCIPAL)
        with open(os.path.join(base, 'database', 'custom_descriptions.json'), 'w', encoding='utf-8') as f:
            json.dump({'descriptions': {'NETFLIX': 'Não troque a senha.\nUse só 1 tela.'}}, f)
        p = patch.object(api_catalogo, 'BASE_DIR', base)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(api_catalogo, 'gerar_catalogo', return_value=[
            {'id': 'x', 'name': 'NETFLIX', 'price': 10, 'stock': 2, 'descricao': 'original', 'duracao': 30,
             'image': 'https://exemplo.test/netflix.png'}])
        p.start()
        self.addCleanup(p.stop)

    def test_api_manda_descricao_personalizada_e_modelo_sem_imagem(self):
        r = api_catalogo.estoque_para_filhos()
        self.assertEqual(r['stock'][0]['descricao'], 'Não troque a senha.\nUse só 1 tela.')
        self.assertNotIn('logo.gif', r['modelo_produto'])
        self.assertNotIn('Prévia atual', r['modelo_produto'])
        self.assertIn('{nome_servico}', r['modelo_produto'])

    def test_filha_usa_modelo_central_com_descricao_em_citacao(self):
        resposta = api_catalogo.estoque_para_filhos()
        filha = tempfile.mkdtemp(dir=self.tmp.name)
        for pasta in ('textos', 'settings', 'database'):
            os.makedirs(os.path.join(filha, pasta))
        with open(os.path.join(filha, 'textos', 'exibir_servico.txt'), 'w', encoding='utf-8') as f:
            f.write('<b>{nome_servico}</b>\n{descricao}')
        cred = {'central_stock_api_url': 'https://principal.test', 'central_stock_api_key': 'k' * 40}
        with open(os.path.join(filha, 'settings', 'credenciais.json'), 'w', encoding='utf-8') as f:
            json.dump(cred, f)
        msg = SimpleNamespace(chat=SimpleNamespace(id=123))
        antigo = os.getcwd()
        os.chdir(filha)
        self.addCleanup(os.chdir, antigo)
        with patch('central.requests.get', return_value=SimpleNamespace(
                status_code=200, raise_for_status=lambda: None, json=lambda: resposta)), \
                patch.object(central.InfoUser, 'saldo', return_value=5.0), \
                patch.object(central.ControleLogins, '_modelo_central', ''):
            texto, _ = central.Textos.exibir_servico(msg, 'NETFLIX')
            self.assertIn('FINALIZAR COMPRA', texto)          # modelo do principal
            self.assertNotIn('logo.gif', texto)               # sem a imagem da logo
            self.assertIn('<blockquote>Não troque a senha.\nUse só 1 tela.</blockquote>', texto)
            # Dono da loja editou o texto do produto: volta a usar o dele.
            central.MudarTexto.exibir_servico('<b>{nome_servico}</b>\n{descricao}')
            texto, _ = central.Textos.exibir_servico(msg, 'NETFLIX')
            self.assertNotIn('FINALIZAR COMPRA', texto)
            self.assertIn('<blockquote>', texto)


if __name__ == '__main__':
    unittest.main()
