"""Regressões de envio premium: API simulada, sem Telegram real."""
import ast
import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import emoji
from telebot import apihelper, types
import emojis_premium as catalogo
import emojis_transporte as transporte


class EmojisGlobaisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for nome, valor in (('ARQ', str(Path(self.tmp.name)/'emojis.json')),
                            ('CRED', str(Path(self.tmp.name)/'cred.json')),
                            ('_cache', {'chave': None, 'mapa': {}, 'regex': None})):
            p = patch.object(catalogo, nome, valor)
            p.start()
            self.addCleanup(p.stop)

    def payload(self, text, mode=None, **campos):
        p = {'text': text, **campos}
        if mode:
            p['parse_mode'] = mode
        return transporte.preparar_payload('sendMessage', p)

    def test_plain_text_preserva_caracteres_e_offsets_utf16(self):
        text = 'Nome <Ana> & saldo 🦄 👍🏽 👨‍👩‍👧‍👦 🇧🇷 1️⃣'
        p = self.payload(text)
        self.assertEqual(p['text'], text)
        entities = json.loads(p['entities'])
        self.assertEqual(len(entities), 5)
        for e in entities:
            raw = text.encode('utf-16-le')[e['offset']*2:(e['offset']+e['length'])*2]
            self.assertTrue(emoji.is_emoji(raw.decode('utf-16-le')))

    def test_emoji_desconhecido_recebe_icone_padrao(self):
        p = self.payload('🦄')
        self.assertEqual(json.loads(p['entities'])[0]['custom_emoji_id'], transporte.PADRAO_ID)

    def test_html_preserva_tags_atributos_codigo_e_emojis_existentes(self):
        text = '<a href="https://site/🦄">🦄 Link</a><code>🔑 senha</code><pre>🦄</pre><tg-emoji emoji-id="123456">✅</tg-emoji>'
        p = self.payload(text, 'HTML')
        self.assertIn('href="https://site/🦄"', p['text'])
        self.assertIn('<code>🔑 senha</code>', p['text'])
        self.assertIn('<pre>🦄</pre>', p['text'])
        self.assertIn('<tg-emoji emoji-id="123456">✅</tg-emoji>', p['text'])
        self.assertEqual(p['text'].count('<tg-emoji'), 2)
        self.assertEqual(transporte.preparar_payload('sendMessage', p), p)

    def test_entidades_html_numericas_nao_viram_markup(self):
        p = self.payload('&#60;b&#62; &#x1F984;', 'HTML')
        self.assertIn('&#60;b&#62;', p['text'])
        self.assertIn('>🦄</tg-emoji>', p['text'])

    def test_entidades_existentes_e_codigos_preservados(self):
        text = '✅ 🦄 🔑'
        entities = [{'type': 'custom_emoji', 'offset': 0, 'length': 1, 'custom_emoji_id': '123456'},
                    {'type': 'bold', 'offset': 2, 'length': 2},
                    {'type': 'code', 'offset': 5, 'length': 2}]
        p = self.payload(text, entities=json.dumps(entities))
        final = json.loads(p['entities'])
        self.assertTrue(all(e in final for e in entities))
        self.assertEqual(sum(e['type'] == 'custom_emoji' for e in final), 2)

    def test_markdown_legado_mantem_negrito_codigo_e_link(self):
        p = self.payload('*Pago ✅* `senha_🦄` [Suporte 🦄](https://site/🦄)', 'Markdown')
        self.assertEqual(p['parse_mode'], 'HTML')
        self.assertIn('<b>Pago <tg-emoji', p['text'])
        self.assertIn('<code>senha_🦄</code>', p['text'])
        self.assertIn('href="https://site/🦄"', p['text'])
        self.assertEqual(p['text'].count('<tg-emoji'), 2)

    def test_markdown_v2_preserva_destino_e_emoji_ja_customizado(self):
        text = '*Pago ✅* `🦄` [Link 🦄](https://site/🦄) ![✅](tg://emoji?id=123456)'
        p = self.payload(text, 'MarkdownV2')
        self.assertEqual(p['parse_mode'], 'MarkdownV2')
        self.assertIn('`🦄`', p['text'])
        self.assertIn('](https://site/🦄)', p['text'])
        self.assertIn('![✅](tg://emoji?id=123456)', p['text'])
        self.assertEqual(p['text'].count('tg://emoji?id='), 3)

    def test_botoes_tiram_emojis_estaticos_preservando_acoes(self):
        buttons = [{'text': '🔥 Comprar 🛒', 'callback_data': '🔥-nao-alterar'},
                   {'text': '🦄', 'url': 'https://site/🦄'},
                   {'text': '🦄 Voltar', 'callback_data': 'x', 'icon_custom_emoji_id': '123456'}]
        p = self.payload('Escolha', reply_markup=json.dumps({'inline_keyboard': [buttons]}))
        row = json.loads(p['reply_markup'])['inline_keyboard'][0]
        self.assertEqual(row[0]['text'], 'Comprar')
        self.assertEqual(row[0]['callback_data'], '🔥-nao-alterar')
        self.assertEqual(row[1]['text'], '·')
        self.assertEqual(row[1]['url'], 'https://site/🦄')
        self.assertEqual(row[2]['icon_custom_emoji_id'], '123456')
        self.assertTrue(all(not emoji.emoji_list(b['text']) for b in row))

    def test_botao_com_html_premium_preserva_id(self):
        p = self.payload('Escolha', reply_markup={'inline_keyboard': [[{
            'text': '<tg-emoji emoji-id="123456">✅</tg-emoji> Continuar', 'callback_data': 'seguir'}]]})
        b = p['reply_markup']['inline_keyboard'][0][0]
        self.assertEqual(b['icon_custom_emoji_id'], '123456')
        self.assertEqual(b['text'], 'Continuar')

    def test_albuns_edicao_midia_e_legendas(self):
        for method in ('sendMediaGroup', 'editMessageMedia'):
            items = [{'type': 'photo', 'media': 'attach://foto', 'caption': '🦄', 'parse_mode': 'HTML'}]
            p = transporte.preparar_payload(method, {'media': json.dumps(items if method == 'sendMediaGroup' else items[0])})
            media = json.loads(p['media'])
            self.assertIn('<tg-emoji', (media[0] if isinstance(media, list) else media)['caption'])

    def test_resultados_inline(self):
        p = transporte.preparar_payload('answerInlineQuery', {'results': json.dumps([{
            'id': '1', 'type': 'article', 'title': 'Item',
            'input_message_content': {'message_text': '🦄', 'parse_mode': 'HTML'}}])})
        self.assertIn('<tg-emoji', json.loads(p['results'])[0]['input_message_content']['message_text'])

    def test_alertas_dados_de_pagamento_e_dice_nao_sao_alterados(self):
        for method in ('answerCallbackQuery', 'sendDice', 'createInvoiceLink', 'getUpdates'):
            p = {'text': '🦄', 'emoji': '🎲', 'payload': '🦄'}
            self.assertEqual(transporte.preparar_payload(method, p), p)

    def test_integracao_apihelper_inclui_parametros_posicionais(self):
        with patch.object(apihelper, '_make_request', Mock(return_value=True)) as sender:
            transporte.instalar()
            apihelper.send_photo('token-ficticio', 1, 'foto', '🦄', parse_mode='HTML')
            self.assertIn('<tg-emoji', sender.call_args.kwargs['params']['caption'])
            apihelper.send_message('token-ficticio', 1, '🦄')
            self.assertEqual(len(json.loads(sender.call_args.kwargs['params']['entities'])), 1)
            wrapped = apihelper._make_request
            transporte.instalar()
            self.assertIs(apihelper._make_request, wrapped)

    def test_nao_muta_payload_original(self):
        original = {'text': '🦄', 'reply_markup': {'inline_keyboard': [[{'text': '🦄 X', 'callback_data': 'x'}]]}}
        antes = copy.deepcopy(original)
        transporte.preparar_payload('sendMessage', original)
        self.assertEqual(original, antes)

    def test_limite_de_emojis_e_mensagem_sem_emoji(self):
        p = self.payload('🦄' * 120)
        self.assertEqual(len(json.loads(p['entities'])), catalogo.MAX_POR_MENSAGEM)
        self.assertEqual(self.payload('Texto simples'), {'text': 'Texto simples'})

    def test_aprende_mapa_e_importa_somente_animados(self):
        bot = Mock()
        bot.get_custom_emoji_stickers.return_value = [SimpleNamespace(set_name='Pacote')]
        bot.get_sticker_set.return_value = SimpleNamespace(stickers=[
            SimpleNamespace(emoji='🦄', custom_emoji_id='123456', is_animated=True, is_video=False),
            SimpleNamespace(emoji='🔥', custom_emoji_id='654321', is_animated=False, is_video=True),
            SimpleNamespace(emoji='🦊', custom_emoji_id='111111', is_animated=False, is_video=False)])
        pacote, nomes = catalogo.importar_pacotes(bot, ['123456'])
        self.assertEqual(pacote, {'🦄': '123456', '🔥': '654321'})
        catalogo.salvar({}, pacote=pacote, nomes_pacotes=nomes)
        self.assertEqual(json.loads(self.payload('🦄')['entities'])[0]['custom_emoji_id'], '123456')

    def test_inventario_unicode_do_codigo_e_convertido(self):
        # Exercita emojis reais do bot: combinações, setas, bandeiras e keycaps.
        textos = []
        for node in ast.walk(ast.parse(Path('bot.py').read_text(encoding='utf-8-sig'))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                textos.extend(e['emoji'] for e in emoji.emoji_list(node.value))
        distintos = set(textos)
        self.assertGreater(len(distintos), 50)
        for item in distintos:
            with self.subTest(emoji=item):
                p = self.payload(item)
                self.assertEqual(len(json.loads(p['entities'])), 1)

    def test_filhos_recebem_catalogo_sem_perder_personalizacoes(self):
        from bot_pai import gerenciador
        origem = Path(self.tmp.name)/'principal'
        destino = Path(self.tmp.name)/'filho'
        (origem/'database').mkdir(parents=True)
        (destino/'database').mkdir(parents=True)
        (origem/'database/emojis_premium.json').write_text(json.dumps({
            'emojis': {'🦄': '123456'}, 'pacote': {'🔥': '654321'}, 'privado': 'nao-copiar'}))
        (destino/'database/emojis_premium.json').write_text(json.dumps({'emojis': {'🦄': '777777'}}))
        with patch.object(gerenciador, 'SOURCE', origem):
            gerenciador._copiar_catalogo_emojis(destino)
        dados = json.loads((destino/'database/emojis_premium.json').read_text(encoding='utf-8'))
        self.assertEqual(dados['emojis']['🦄'], '777777')
        self.assertEqual(dados['pacote']['🔥'], '654321')
        self.assertNotIn('privado', dados)

    def test_botao_so_com_tag_premium_nao_fica_vazio(self):
        tree = ast.parse(Path('bot.py').read_text(encoding='utf-8-sig'))
        func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_patched_button_to_dict')
        import re
        env = {'re': re, '_original_button_to_dict': lambda self: {
            'text': '<tg-emoji emoji-id="123456">✅</tg-emoji>', 'callback_data': 'x'}}
        exec(compile(ast.Module(body=[func], type_ignores=[]), 'bot.py', 'exec'), env)
        b = env['_patched_button_to_dict'](SimpleNamespace())
        self.assertEqual(b['text'], '·')
        self.assertEqual(b['icon_custom_emoji_id'], '123456')


if __name__ == '__main__':
    unittest.main()
