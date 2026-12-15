"""Foto de perfil do Telegram no site: sem rede real (requests simulado)."""
import os
import tempfile
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import webapp


def _jpeg():
    from PIL import Image
    buf = BytesIO()
    Image.new('RGB', (640, 640), (200, 30, 30)).save(buf, 'JPEG')
    return buf.getvalue()


class _Resp:
    def __init__(self, dados=None, conteudo=b'', status=200):
        self._dados, self.content, self.status_code = dados, conteudo, status

    def json(self):
        return self._dados


def _telegram(com_foto=True):
    def get(url, params=None, timeout=None):
        if url.endswith('/getUserProfilePhotos'):
            fotos = [[{'file_id': 'pequena', 'width': 160}, {'file_id': 'grande', 'width': 640}]] if com_foto else []
            return _Resp({'ok': True, 'result': {'total_count': len(fotos), 'photos': fotos}})
        if url.endswith('/getFile'):
            return _Resp({'ok': True, 'result': {'file_path': 'photos/f.jpg'}})
        return _Resp(conteudo=_jpeg())
    return get


class AvatarTelegramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        api = SimpleNamespace(CredentialsChange=SimpleNamespace(token_bot=lambda: '111:' + 'a' * 35))
        for nome, valor in (('_AV_DIR', self.tmp.name), ('G', {'api': api}),
                            ('_tg_sem_foto', {}), ('_tg_baixando', set())):
            p = patch.object(webapp, nome, valor)
            p.start()
            self.addCleanup(p.stop)

    def test_sem_avatar_escolhido_usa_foto_do_telegram(self):
        with patch('requests.get', side_effect=_telegram()):
            av = webapp._avatar_pub({'avatar': {'tipo': 'inicial'}}, 123456789)
        self.assertEqual(av['tipo'], 'foto')
        self.assertTrue(av['telegram'])
        self.assertFalse(av['tem_foto'])
        arq = av['url'].split('/avatar/')[1].split('?')[0]
        self.assertRegex(arq, webapp._RE_AVF)
        self.assertNotIn('123456789', av['url'])  # o nome do arquivo não revela o ID
        from PIL import Image
        self.assertEqual(Image.open(os.path.join(self.tmp.name, arq)).size, (320, 320))

    def test_inicial_escolhida_de_proposito_e_emoji_nao_trocam(self):
        with patch('requests.get', side_effect=_telegram()) as get:
            self.assertEqual(webapp._avatar_pub({'avatar': {'tipo': 'inicial', 'auto': False}}, 123456789)['tipo'], 'inicial')
            self.assertEqual(webapp._avatar_pub({'avatar': {'tipo': 'emoji'}}, 123456789)['tipo'], 'emoji')
        get.assert_not_called()

    def test_conta_de_email_e_quem_nao_tem_foto(self):
        with patch('requests.get', side_effect=_telegram()) as get:
            av = webapp._avatar_pub({'avatar': {'tipo': 'inicial'}}, webapp.WEB_BASE + 5)
        self.assertEqual(av['tipo'], 'inicial')
        get.assert_not_called()
        with patch('requests.get', side_effect=_telegram(com_foto=False)) as get:
            self.assertEqual(webapp._avatar_pub({'avatar': {'tipo': 'inicial'}}, 222222222)['tipo'], 'inicial')
            webapp._avatar_pub({'avatar': {'tipo': 'inicial'}}, 222222222)
        self.assertEqual(get.call_count, 1)  # sem foto: não pergunta de novo a cada carregamento

    def test_falha_de_rede_nao_quebra(self):
        with patch('requests.get', side_effect=OSError('sem rede')):
            av = webapp._avatar_pub({'avatar': {'tipo': 'inicial'}}, 333333333)
        self.assertEqual(av['tipo'], 'inicial')


if __name__ == '__main__':
    unittest.main()
