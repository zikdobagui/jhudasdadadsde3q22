"""Aviso de novo cliente no canal de referências."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as N
import unittest
from unittest.mock import Mock, patch

import boas_vindas


class BoasVindasTests(unittest.TestCase):
    def test_emojis_viram_premium_fora_de_code_e_com_fe0f(self):
        saida = boas_vindas.premiumizar('🎉 oi <code>🎉</code> ⚠️ ⚠', {'🎉': '111111111'})
        self.assertIn('<tg-emoji emoji-id="111111111">🎉</tg-emoji> oi <code>🎉</code>', saida)
        self.assertEqual(saida.count('emoji-id="5447644880824181073"'), 2)  # com e sem FE0F
        self.assertEqual(boas_vindas.premiumizar(saida), saida)  # não duplica tg-emoji

    def test_montar_escapa_dados_do_cliente(self):
        u = N(id=42, first_name='<b>Ana</b>', last_name=None, username=None)
        texto = boas_vindas.montar({'texto': 'Oi {nome} {username} {id} {loja}'}, u, 'Loja & Cia')
        self.assertEqual(texto, 'Oi &lt;b&gt;Ana&lt;/b&gt; sem usuário 42 Loja &amp; Cia')

    def test_envia_com_foto_e_cai_para_sem_premium(self):
        bot = Mock()
        bot.get_user_profile_photos.return_value = N(total_count=1, photos=[[N(file_id='p1'), N(file_id='p2')]])
        bot.send_photo.side_effect = [Exception('ENTITY_TEXT_INVALID'), None]
        cfg = {'ativo': True, 'canal': '-1001234567890'}
        self.assertTrue(boas_vindas._enviar(bot, cfg, N(id=7, first_name='Ana', last_name='', username='ana'), 'Loja'))
        args = bot.send_photo.call_args_list
        self.assertEqual(args[1].args[:2], (-1001234567890, 'p2'))
        self.assertIn('tg-emoji', args[0].kwargs['caption'])
        self.assertNotIn('tg-emoji', args[1].kwargs['caption'])

    def test_configuracao_desligada_ou_sem_canal(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / 'c.json'
            for cfg, esperado in (({'ativo': False, 'canal': '-100123456'}, None), ({'ativo': True, 'canal': ''}, None),
                                  ({'ativo': True, 'canal': '-100123456'}, True)):
                arq.write_text(json.dumps({'boas_vindas': cfg}), encoding='utf-8')
                self.assertEqual(bool(boas_vindas.configuracao(str(arq))), bool(esperado))

    def test_ids_da_mensagem(self):
        msg = N(text='/emojiid 🎉🔥', caption=None, caption_entities=None,
                entities=[N(type='bot_command', offset=0, length=8),
                          N(type='custom_emoji', offset=9, length=2, custom_emoji_id='111'),
                          N(type='custom_emoji', offset=11, length=2, custom_emoji_id='222')])
        self.assertEqual(boas_vindas.ids_da_mensagem(msg), ['🎉 = 111', '🔥 = 222'])


    def test_so_emojis_premium_e_salvar_local(self):
        so = N(text='🎉 🔥', entities=[N(type='custom_emoji', offset=0, length=2, custom_emoji_id='111'),
                                       N(type='custom_emoji', offset=3, length=2, custom_emoji_id='222')], caption=None, caption_entities=None)
        misto = N(text='oi 🎉', entities=[N(type='custom_emoji', offset=3, length=2, custom_emoji_id='111')])
        self.assertTrue(boas_vindas.so_emojis_premium(so))
        self.assertFalse(boas_vindas.so_emojis_premium(misto))
        self.assertEqual(boas_vindas.emojis_da_mensagem(so), {'🎉': '111', '🔥': '222'})
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / 'c.json'
            arq.write_text(json.dumps({'api-bot': 'x', 'boas_vindas': {'emojis': {'⭐': '9'}}}), encoding='utf-8')
            self.assertEqual(boas_vindas.salvar_local({'🎉': '111'}, str(arq)), 2)
            dados = json.loads(arq.read_text(encoding='utf-8'))
            self.assertEqual(dados['api-bot'], 'x')
            self.assertEqual(dados['boas_vindas']['emojis'], {'⭐': '9', '🎉': '111'})

if __name__ == '__main__':
    unittest.main()
