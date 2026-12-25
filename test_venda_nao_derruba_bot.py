"""Uma venda (ou um soluço de rede durante ela) não pode tirar o bot do ar."""
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

import requests

import api_catalogo
import polling_seguro
import start
from bot_pai import filho_bootstrap, gerenciador

# Bot real do telebot, com o Telegram simulado: o 1º atendimento falha, o 2º tem que responder.
CODIGO_POLLING = '''
import json, os, sys, threading, time
import telebot
from telebot import apihelper
import polling_seguro
class R:
    status_code = 200
    reason = ''
    def __init__(self, r): self.text = json.dumps({'ok': True, 'result': r})
    def json(self): return json.loads(self.text)
entregues = []
def sender(method, url, **k):
    if url.endswith('/getMe'): return R({'id': 1, 'is_bot': True, 'first_name': 'b', 'username': 'b'})
    if url.endswith('/getUpdates'):
        if len(entregues) >= 2: time.sleep(.2); return R([])
        i = len(entregues) + 1; entregues.append(i)
        return R([{'update_id': i, 'message': {'message_id': i, 'date': 1, 'text': 'venda%d' % i,
                   'chat': {'id': 1, 'type': 'private'}, 'from': {'id': 1, 'is_bot': False, 'first_name': 'c'}}}])
    return R(True)
apihelper.CUSTOM_REQUEST_SENDER = sender
usar = sys.argv[1] == 'corrigido'
bot = telebot.TeleBot('1:a', **({'exception_handler': polling_seguro.ErrosDeAtendimento()} if usar else {}))
@bot.message_handler(func=lambda m: True)
def venda(m):
    if m.text == 'venda1': raise ValueError('falha na venda')
    time.sleep(1); print('SEGUIU', flush=True); os._exit(0)
try:
    bot.polling(non_stop=True, timeout=1, long_polling_timeout=1)
except ValueError:
    print('CAIU', flush=True); os._exit(0)
'''


class PollingTests(unittest.TestCase):
    def rodar(self, modo):
        r = subprocess.run([sys.executable, '-c', CODIGO_POLLING, modo], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=30)
        return r.stdout + r.stderr

    def test_erro_no_atendimento_nao_encerra_o_polling(self):
        saida = self.rodar('corrigido')
        self.assertIn('SEGUIU', saida)
        self.assertNotIn('CAIU', saida)
        self.assertIn('falha na venda', saida)

    def test_sem_a_protecao_o_polling_cai(self):
        self.assertIn('CAIU', self.rodar('antigo'))

    def test_erro_do_proprio_polling_segue_o_tratamento_normal(self):
        self.assertFalse(polling_seguro.ErrosDeAtendimento().handle(ValueError('x')))

    def test_token_nao_vai_para_o_log(self):
        texto = polling_seguro.sem_token('url: /bot123456789:' + 'A' * 35 + '/sendMessage')
        self.assertEqual(texto, 'url: /bot<token>/sendMessage')

    def test_espera_volta_ao_minimo_depois_de_estavel(self):
        self.assertEqual(polling_seguro.proxima_espera(48, 0, 61), 3)
        self.assertEqual(polling_seguro.proxima_espera(48, 0, 5), 48)


class ReservaTests(unittest.TestCase):
    def test_reserva_responde_sem_esperar_o_telegram(self):
        liberar, chamou = threading.Event(), threading.Event()

        def lento(*a):
            chamou.set()
            liberar.wait(10)
        h = object.__new__(api_catalogo.Handler)
        h.path, h.headers, h.client_address = '/api/stock/reserve', {}, ('127.0.0.1', 1)
        h._autorizado, h._ler_json = Mock(return_value='123'), Mock(return_value={'service': 'P'})
        h._responder_json = Mock()
        with patch.object(api_catalogo, '_rate_limited', return_value=False), \
             patch.object(api_catalogo, 'reservar_primeiro_acesso', return_value=(True, 'reserved', {'nome': 'P'})), \
             patch.object(api_catalogo, 'notificar_venda_api', side_effect=lento):
            try:
                inicio = time.monotonic()
                h.do_POST()
                self.assertLess(time.monotonic() - inicio, 5)
                h._responder_json.assert_called_once_with(200, {'access': {'nome': 'P'}})
                self.assertTrue(chamou.wait(5))
            finally:
                liberar.set()


class LicencaTests(unittest.TestCase):
    class Saiu(BaseException):
        pass

    def revalidar(self, respostas):
        """Roda só o laço revalidar() do bootstrap com as respostas dadas; devolve o código de saída."""
        alvos = {}

        def thread(target, name, daemon):
            alvos[name] = target
            return Mock()
        dormidas = iter([None] * (len(respostas) - 1))

        def dormir(_):
            if next(dormidas, 'fim') == 'fim':
                raise self.Saiu('fim')
        sair = Mock(side_effect=lambda c: (_ for _ in ()).throw(self.Saiu(c)))
        with patch.object(filho_bootstrap, 'travar_instancia', return_value=Mock()), \
             patch.object(filho_bootstrap, 'informar_estado'), \
             patch.object(filho_bootstrap.Path, 'read_text', return_value='{}'), \
             patch.object(filho_bootstrap.runpy, 'run_path'), \
             patch.object(filho_bootstrap, 'consultar', side_effect=respostas), \
             patch.object(filho_bootstrap.threading, 'Thread', side_effect=thread), \
             patch.object(filho_bootstrap.time, 'sleep', side_effect=dormir), \
             patch.object(filho_bootstrap.os, '_exit', sair), \
             patch.dict(filho_bootstrap.os.environ):
            filho_bootstrap.main()
            with self.assertRaises(self.Saiu) as c:
                alvos['licenca-api']()
        return c.exception.args[0]

    def test_falha_de_rede_nao_derruba_o_filho(self):
        self.assertEqual(self.revalidar([90, requests.Timeout(), requests.ConnectionError(), 90]), 'fim')

    def test_licenca_recusada_encerra_na_hora(self):
        self.assertEqual(self.revalidar([90, filho_bootstrap.LicencaRecusada('desligada'), 90]), 3)

    def test_resposta_negativa_vira_recusa(self):
        resposta = Mock()
        resposta.json.return_value = {'valido': False}
        with patch.object(filho_bootstrap.requests, 'post', return_value=resposta):
            with self.assertRaises(filho_bootstrap.LicencaRecusada):
                filho_bootstrap.consultar(dict(api_url='https://site.test', bot_id='B', segredo='s', runner_id='r'))


class GerenciadorTests(unittest.TestCase):
    def setUp(self):
        self.m = gerenciador.Gerenciador({'api_url': 'http://127.0.0.1:1', 'runner_id': 'r'})
        self.m.encerrar = Mock()

    @staticmethod
    def http(status):
        return requests.HTTPError(response=Mock(status_code=status))

    def test_falha_curta_mantem_os_bots(self):
        for erro in (requests.Timeout(), requests.ConnectionError(), self.http(500), self.http(429)):
            self.assertFalse(self.m.tratar_falha(erro))
        self.m.encerrar.assert_not_called()

    def test_falha_longa_para_os_bots(self):
        self.m.confirmado_em -= gerenciador.TOLERANCIA_FALHA_SEG + 1
        self.assertTrue(self.m.tratar_falha(requests.Timeout()))
        self.m.encerrar.assert_called_once()

    def test_recusa_do_servidor_para_na_hora(self):
        self.assertTrue(self.m.tratar_falha(self.http(401)))
        self.m.encerrar.assert_called_once()



class StartTests(unittest.TestCase):
    def rodar(self, codigo_saida, atualizou=False):
        """Bot Pai morre uma vez; devolve (bots criados, gerenciador, vezes que o gerenciador subiu)."""
        morto, vivo, runner = Mock(), Mock(), Mock()
        morto.poll.return_value = codigo_saida
        vivo.poll.return_value = runner.poll.return_value = None
        # voltas do laço: 1ª sobe o gerenciador; depois o Pai aparece morto; por fim Ctrl+C
        morto.poll.side_effect = [None, codigo_saida, codigo_saida, codigo_saida]
        fim_antes = []

        def dormir(_):
            if criar.call_count == 2 and len(fim_antes) < 1:
                fim_antes.append(runner.terminate.call_count)
                raise KeyboardInterrupt
        with patch.object(start, 'auto_update', side_effect=[False, atualizou]), \
             patch.object(start, 'credenciais_disponiveis', return_value=True), \
             patch.object(start, 'iniciar_bot', side_effect=[morto, vivo]) as criar, \
             patch.object(start, 'hospedagem_local_ativada', return_value=True), \
             patch.object(start, 'iniciar_hospedagem_local', return_value=runner), \
             patch.object(start.time, 'sleep', side_effect=dormir):
            start.start_scripts()
        return criar.call_count, fim_antes[0]

    def test_queda_do_pai_religa_so_o_pai(self):
        for codigo in (0, 1, -9):
            self.assertEqual(self.rodar(codigo), (2, 0))

    def test_codigo_novo_reinicia_tambem_os_filhos(self):
        self.assertEqual(self.rodar(0, atualizou=True), (2, 1))

    def test_espera_para_religar(self):
        self.assertEqual(start.proxima_espera(None, 1), 3)
        self.assertEqual(start.proxima_espera(3, 1), 6)
        self.assertEqual(start.proxima_espera(48, 1), 60)
        self.assertEqual(start.proxima_espera(60, 600), 3)


if __name__ == '__main__':
    unittest.main()
