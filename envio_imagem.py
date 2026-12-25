# -*- coding: utf-8 -*-
"""Mensagem com imagem opcional, usada pela transmissão do painel ADM e pelos bots filhos.

Os emojis viram premium em emojis_transporte.py, tanto no texto quanto na legenda da foto.
"""
import base64
import html
import re
import time
from io import BytesIO

LEGENDA_MAX = 1024          # limite do Telegram para a legenda de uma foto
IMAGEM_MAX_BYTES = 450_000
PIXELS_MAX = 4_000_000
LADO_MAX = 1280
_RE_DATAURL = re.compile(r'^data:image/(?:png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=]+)$')


class ErroImagem(ValueError):
    pass


def ler_dataurl(dataurl):
    """Imagem escolhida no painel -> JPEG recodificado (nada do arquivo original sobrevive)."""
    m = _RE_DATAURL.match(str(dataurl or ''))
    if not m:
        raise ErroImagem('Imagem inválida. Use JPG, PNG ou WEBP.')
    try:
        bruto = base64.b64decode(m.group(1), validate=True)
    except ValueError:
        raise ErroImagem('Imagem inválida. Use JPG, PNG ou WEBP.')
    if len(bruto) > IMAGEM_MAX_BYTES:
        raise ErroImagem('Imagem muito grande. Escolha outra menor.')
    try:
        from PIL import Image, ImageOps
        im = Image.open(BytesIO(bruto))
        if im.width * im.height > PIXELS_MAX:
            raise ErroImagem('Imagem muito grande. Escolha outra menor.')
        if max(im.size) > 20 * min(im.size):
            raise ErroImagem('Imagem comprida demais: o Telegram não aceita esse formato.')
        im = ImageOps.exif_transpose(im).convert('RGBA')
        fundo = Image.new('RGBA', im.size, (255, 255, 255, 255))
        fundo.alpha_composite(im)
        im = fundo.convert('RGB')
        im.thumbnail((LADO_MAX, LADO_MAX), Image.LANCZOS)
        saida = BytesIO()
        im.save(saida, 'JPEG', quality=86, optimize=True)
        return saida.getvalue()
    except ErroImagem:
        raise
    except Exception:
        raise ErroImagem('Não consegui ler essa imagem. Tente outra (JPG ou PNG).')


def tamanho_visivel(texto):
    """Tamanho que o Telegram conta: sem as tags HTML, em unidades UTF-16."""
    limpo = html.unescape(re.sub(r'<[^>]*>', '', texto or ''))
    return len(limpo.encode('utf-16-le')) // 2


class Mensagem:
    """Uma mensagem para um ou vários clientes. A imagem só sobe uma vez; depois vai pelo file_id."""

    def __init__(self, bot, texto, markup=None, imagem=None, dormir=time.sleep, previa_link=True):
        self.bot, self.texto, self.markup, self.dormir = bot, texto or '', markup, dormir
        self.foto = imagem or None
        self.opcoes = {} if previa_link else {'disable_web_page_preview': True}

    def _tentar(self, funcao, *args, **kwargs):
        """Repete uma vez quando o Telegram pede para esperar (429)."""
        try:
            return funcao(*args, **kwargs)
        except Exception as erro:
            espera = (getattr(erro, 'result_json', None) or {}).get('parameters', {}).get('retry_after')
            if getattr(erro, 'error_code', None) != 429 or not espera:
                raise
            self.dormir(min(float(espera), 60))
            return funcao(*args, **kwargs)

    def _mandar_foto(self, uid, **kwargs):
        enviada = self._tentar(self.bot.send_photo, uid, self.foto, **kwargs)
        fotos = getattr(enviada, 'photo', None)
        if isinstance(self.foto, bytes) and isinstance(fotos, (list, tuple)) and fotos:
            self.foto = fotos[-1].file_id

    def enviar(self, uid):
        """Levanta a exceção do Telegram se o cliente não puder receber."""
        uid = int(uid)
        if self.foto and tamanho_visivel(self.texto) <= LEGENDA_MAX:
            legenda = {'caption': self.texto, 'parse_mode': 'HTML'} if self.texto else {}
            return self._mandar_foto(uid, reply_markup=self.markup, **legenda)
        if self.foto:   # texto não cabe na legenda: foto primeiro, texto completo logo abaixo
            self._mandar_foto(uid)
        self._tentar(self.bot.send_message, uid, self.texto, parse_mode='HTML',
                     reply_markup=self.markup, **self.opcoes)
