import unittest
from unittest.mock import Mock, patch

import requests
import telegram_rede as rede


class TelegramRedeTests(unittest.TestCase):
    def test_rota_direta_ignora_proxy_do_ambiente(self):
        rotas = rede._montar_rotas({'forcar_ipv4': False, 'proxy': '', 'api_url': ''})
        direta = next(r for r in rotas if r.get('trust_env') is False)
        with patch.object(rede, '_rotas', [direta]), patch.object(rede, '_indice_rota', 0), \
                patch.object(rede, '_local', rede.threading.local()):
            sessao = rede._sessao()
            self.assertFalse(sessao.trust_env)
            sessao.close()

    def test_timeout_registra_falha_apos_tentativas(self):
        sessao = Mock()
        sessao.request.side_effect = requests.exceptions.ReadTimeout('timeout')
        with patch.object(rede, '_sessao', return_value=sessao), \
                patch.object(rede, '_resetar_sessao') as resetar, \
                patch.object(rede, '_registrar_resultado') as registrar, \
                patch.object(rede.time, 'sleep'):
            with self.assertRaises(requests.exceptions.ReadTimeout):
                rede._enviar('get', 'https://api.telegram.org/test')
            self.assertEqual(sessao.request.call_count, 3)
            self.assertEqual(resetar.call_count, 3)
            registrar.assert_called_once_with(False)

    def test_upload_nao_repete_apos_timeout(self):
        sessao = Mock()
        sessao.request.side_effect = requests.exceptions.ReadTimeout('timeout')
        with patch.object(rede, '_sessao', return_value=sessao), \
                patch.object(rede, '_resetar_sessao'), \
                patch.object(rede, '_registrar_resultado'):
            with self.assertRaises(requests.exceptions.ReadTimeout):
                rede._enviar('post', 'https://api.telegram.org/test', files={'document': b'test'})
            self.assertEqual(sessao.request.call_count, 1)


if __name__ == '__main__':
    unittest.main()
