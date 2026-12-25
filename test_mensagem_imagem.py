"""Imagem nas mensagens do painel: transmissão do ADM, fila do bot filho e emojis premium na legenda."""
import base64
from io import BytesIO
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import telebot
from telebot import apihelper

import admin_painel
import botpai_servidor as servidor
import emojis_transporte
import envio_imagem
import test_botpai_clientes as base


def dataurl(tamanho=(60, 40), formato='PNG', modo='RGB'):
    saida = BytesIO()
    Image.new(modo, tamanho, 'red').save(saida, formato)
    return f'data:image/{formato.lower()};base64,' + base64.b64encode(saida.getvalue()).decode()


class Recusa(Exception):
    error_code = 429
    result_json = {'parameters': {'retry_after': 2}}


def foto(file_id='F1'):
    return SimpleNamespace(photo=[SimpleNamespace(file_id='mini'), SimpleNamespace(file_id=file_id)])


class ImagemTests(unittest.TestCase):
    def test_recodifica_em_jpeg_e_limita_o_lado(self):
        im = Image.open(BytesIO(envio_imagem.ler_dataurl(dataurl((1800, 900)))))
        self.assertEqual((im.format, im.size), ('JPEG', (1280, 640)))
        envio_imagem.ler_dataurl(dataurl(modo='RGBA'))

    def test_recusa_o_que_nao_e_imagem(self):
        for ruim in ('', 'x', 'data:text/html;base64,AAAA', 'data:image/png;base64,AAAA',
                     dataurl((3000, 3000)), dataurl((2000, 10)),
                     'data:image/png;base64,' + 'A' * 700_000):
            with self.assertRaises(envio_imagem.ErroImagem):
                envio_imagem.ler_dataurl(ruim)

    def test_sobe_uma_vez_e_reaproveita_o_file_id(self):
        bot = Mock()
        bot.send_photo.return_value = foto()
        m = envio_imagem.Mensagem(bot, '<b>Oi</b>', 'MK', b'jpg')
        m.enviar(1)
        m.enviar('2')
        self.assertEqual([c.args for c in bot.send_photo.call_args_list], [(1, b'jpg'), (2, 'F1')])
        self.assertEqual(bot.send_photo.call_args.kwargs,
                         {'reply_markup': 'MK', 'caption': '<b>Oi</b>', 'parse_mode': 'HTML'})
        bot.send_message.assert_not_called()

    def test_texto_longo_vai_abaixo_da_foto(self):
        bot = Mock()
        bot.send_photo.return_value = foto()
        envio_imagem.Mensagem(bot, 'x' * 1025, 'MK', b'jpg').enviar(1)
        self.assertEqual(bot.send_photo.call_args.kwargs, {})
        self.assertEqual(bot.send_message.call_args.kwargs['reply_markup'], 'MK')
        # as tags não contam; emoji conta 2
        self.assertEqual(envio_imagem.tamanho_visivel('<b>a&amp;b</b>🎁'), 5)

    def test_limite_do_telegram_no_texto_nao_repete_a_foto(self):
        bot, dormir = Mock(), Mock()
        bot.send_photo.return_value = foto()
        bot.send_message.side_effect = [Recusa(), None]
        envio_imagem.Mensagem(bot, 'x' * 2000, None, b'jpg', dormir).enviar(1)
        self.assertEqual((bot.send_photo.call_count, bot.send_message.call_count), (1, 2))
        dormir.assert_called_once_with(2.0)

    def test_emojis_da_legenda_e_do_texto_saem_premium(self):
        enviados = []

        def http(token, metodo, method='get', params=None, files=None):
            enviados.append((metodo, params, files))
            return {'message_id': 1, 'date': 1, 'chat': {'id': 1, 'type': 'private'},
                    'photo': [{'file_id': 'F', 'file_unique_id': 'u', 'width': 1, 'height': 1}]}
        with patch.object(apihelper, '_make_request', http):
            emojis_transporte.instalar()
            bot = telebot.TeleBot('1:a', threaded=False)
            envio_imagem.Mensagem(bot, '🎁 <b>Promo 🔥</b>', None, b'jpg').enviar(1)
            envio_imagem.Mensagem(bot, '🎁 Oi').enviar(1)
        (m1, p1, f1), (m2, p2, _) = enviados
        self.assertEqual((m1, m2), ('sendPhoto', 'sendMessage'))
        self.assertEqual(f1, {'photo': b'jpg'})
        self.assertEqual(p1['caption'].count('<tg-emoji emoji-id='), 2)
        self.assertEqual(p2['text'].count('<tg-emoji emoji-id='), 1)


class TransmissaoTests(unittest.TestCase):
    def transmitir(self, d):
        con = sqlite3.connect(':memory:')
        con.row_factory = sqlite3.Row
        con.execute('CREATE TABLE users (user_id INTEGER, banned TEXT)')
        con.executemany('INSERT INTO users VALUES (?,?)', [(1, 'False'), (2, 'True'), (3, 'False')])
        bot = Mock()
        bot.send_photo.return_value = foto()

        class Direta:
            def __init__(self, target, **k): self.start = target
        with patch.object(admin_painel, '_con', return_value=con), patch.object(admin_painel, '_registrar'), \
             patch.object(admin_painel.threading, 'Thread', Direta), patch.object(admin_painel.time, 'sleep'), \
             patch.dict(admin_painel._transm, {'rodando': False}):
            r = admin_painel._transmitir({'bot': bot}, None, {'confirmar': True, **d}, 10 ** 13)
        return r, bot

    def test_com_e_sem_imagem(self):
        r, bot = self.transmitir({'texto': 'Promo', 'imagem': dataurl()})
        self.assertEqual((r['total'], [c.args[0] for c in bot.send_photo.call_args_list]), (2, [1, 3]))
        _, bot = self.transmitir({'texto': 'Promo'})
        bot.send_photo.assert_not_called()
        self.assertEqual(bot.send_message.call_count, 2)
        _, bot = self.transmitir({'texto': '', 'imagem': dataurl()})
        self.assertEqual(bot.send_photo.call_count, 2)

    def test_recusas(self):
        for d in ({'texto': ''}, {'texto': 'Promo', 'imagem': 'lixo'}, {'texto': 'x' * 3501, 'imagem': dataurl()}):
            with self.assertRaises(admin_painel.ErroAdmin):
                self.transmitir(d)


class FilaFilhoTests(base.Base):
    def midias(self):
        con = servidor._con()
        try:
            return con.execute('SELECT COUNT(*) FROM filho_midias').fetchone()[0]
        finally:
            con.close()

    def mandar(self, bot, **d):
        return servidor.comando({**self.auth(bot), 'tipo': 'mensagem', 'alvo': 'cliente', 'user_id': '123456',
                                 'texto': 'Oi', 'imagem': dataurl(), **d}, 'ip')['comando']

    def test_imagem_vai_ate_o_filho_e_sai_do_banco(self):
        bot = self.criar()
        lic = self.filho(bot)
        self.assertEqual(self.mandar(bot)['resumo'], 'Mensagem com imagem para 123456')
        self.assertEqual(self.midias(), 1)
        cmd, = servidor.filho_sync(lic)['comandos']
        self.assertTrue(base64.b64decode(cmd['dados']['imagem']).startswith(b'\xff\xd8'))
        self.assertEqual(self.midias(), 0)
        self.assertNotIn('imagem', json.dumps(servidor.comandos(self.auth(bot), 'ip')['comandos'][0]['resultado']))
        # o worker do filho manda a foto com a legenda
        w = base.WorkerTests('test_snapshot_resumo')
        w.setUp()
        self.addCleanup(w.doCleanups)
        w.bot.send_photo.return_value = foto()
        w.sinc.executar({**cmd, 'dados': {**cmd['dados'], 'user_id': '111111'}})
        self.assertEqual(w.bot.send_photo.call_args.kwargs['caption'], 'Oi')
        self.assertEqual(w.sinc.resultados[0]['status'], 'feito')
        w.sinc.executar({'id': 99, 'tipo': 'mensagem', 'dados': {'alvo': 'cliente', 'user_id': '111111',
                                                                 'texto': 'Oi', 'imagem': ''}})
        self.assertEqual(w.sinc.resultados[1]['status'], 'erro')   # imagem perdida: não manda pela metade
        self.assertEqual(w.bot.send_photo.call_count, 1)

    def test_entrega_poucas_imagens_por_vez_e_na_ordem(self):
        bot = self.criar()
        lic = self.filho(bot)
        ids = [self.mandar(bot)['id'] for _ in range(4)] + [self.mandar(bot, imagem='')['id']]
        self.assertEqual([c['id'] for c in servidor.filho_sync(lic)['comandos']], ids[:3])
        self.assertEqual([c['id'] for c in servidor.filho_sync(lic)['comandos']], ids[3:])

    def test_recusas_nao_deixam_nada_na_fila(self):
        bot = self.criar()
        for d in ({'imagem': 'lixo'}, {'imagem': '', 'texto': ''}):
            with self.assertRaises(servidor.ErroBotPai):
                self.mandar(bot, **d)
        with self.assertRaises(servidor.ErroBotPai):   # sem login a imagem nem é aberta
            with patch.object(envio_imagem, 'ler_dataurl', side_effect=AssertionError):
                servidor.comando({'bot_id': bot['bot_id'], 'chave': 'x', 'tipo': 'mensagem', 'alvo': 'todos',
                                  'texto': 'a', 'imagem': dataurl()}, 'ip')
        self.assertEqual((self.midias(), servidor.comandos(self.auth(bot), 'ip')['comandos']), (0, []))
        with patch.object(servidor, 'MIDIAS_NA_FILA', 1):
            self.mandar(bot, texto='')
            with self.assertRaises(servidor.ErroBotPai) as e:
                self.mandar(bot)
        self.assertEqual(e.exception.status, 429)


if __name__ == '__main__':
    unittest.main()
