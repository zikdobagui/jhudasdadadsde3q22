"""Checkout Pix unico para todas as gateways (Mercado Pago, PushinPay, MisticPay, NexGet, VirtualPay).

Fluxo: a gateway cria a cobranca -> registrar() guarda o Pix com um token aleatorio
(256 bits) -> o bot manda UMA foto (QR de Ano-Novo) com o botao "Abrir tela de pagamento"
que abre <site>/pagar/<token> como Mini App. A pagina so consulta pelo token.

Loja principal: o proprio site (webapp.py) guarda e serve o checkout.
Loja filha (BOTPAI_FILHO=1, sem site proprio): o filho envia o checkout ao site do
Bot Pai (/api/pix-checkout/filho) autenticado com bot_id/segredo/runner_id do
licenca.json; o site principal so aceita de bots com licenca valida e cada filho so
altera o status dos proprios tokens. Sem https disponivel: volta ao QR no chat.
"""
from contextlib import contextmanager
import base64
import html
import io
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit

DB_PATH = 'database/pix_checkout.db'
TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{43}')
STATUS_VALIDOS = ('pending', 'paid', 'expired', 'canceled')
RETENCAO = 3 * 86400
BOTAO_ABRIR = '✨ Abrir tela de pagamento'
BOTAO_AGUARDANDO = '🕒 Aguardando Pagamento...'
ROTA_FILHO = '/api/pix-checkout/filho'

_limites = {}
_limites_lock = threading.Lock()


class ErroCheckout(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


# ------------------------------------------------------------------ banco
@contextmanager
def _db(criar=True):
    if not criar and not os.path.exists(DB_PATH):
        yield None
        return
    os.makedirs(os.path.dirname(DB_PATH) or '.', exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS checkouts (token TEXT PRIMARY KEY, id_pag TEXT, uid INTEGER, "
                       "valor REAL, copia TEXT, expira_em REAL, criado REAL, status TEXT DEFAULT 'pending', "
                       "message_id INTEGER DEFAULT 0, loja TEXT DEFAULT '', gateway TEXT DEFAULT '', origem TEXT DEFAULT '')")
            db.execute('CREATE INDEX IF NOT EXISTS checkouts_id_pag ON checkouts(id_pag)')
            yield db
    finally:
        db.close()


def _filho():
    return os.environ.get('BOTPAI_FILHO') == '1'


def _cred():
    try:
        with open('settings/credenciais.json', encoding='utf-8-sig') as f:
            return json.load(f)
    except Exception:
        return {}


def _licenca():
    try:
        with open('licenca.json', encoding='utf-8-sig') as f:
            d = json.load(f)
        return d if all(d.get(k) for k in ('api_url', 'bot_id', 'segredo', 'runner_id')) else None
    except Exception:
        return None


def _https(url):
    url = str(url or '').strip().rstrip('/')
    parts = urlsplit(url)
    return url if parts.scheme == 'https' and parts.netloc else None


def base_publica():
    """Site https que serve /pagar/<token>, ou None (Telegram exige https em Mini Apps)."""
    if _filho():
        lic = _licenca()
        if not lic:
            return None
        # Endereco publico do site do Bot Pai (o gerenciador passa <site>/botpai); no modo
        # --local o licenca.json aponta para http://127.0.0.1, que serve so para o POST interno.
        painel = str(os.environ.get('BOTPAI_PAINEL_URL') or '').strip().rstrip('/')
        if painel.endswith('/botpai'):
            painel = painel[:-len('/botpai')]
        return _https(painel) or _https(lic['api_url'])
    try:
        import webapp
        return _https(webapp.url_publica())
    except Exception:
        return None


def nome_loja():
    cred = _cred()
    if _filho():
        nome = cred.get('botpai_nome_loja') or 'Minha loja'
    else:
        nome = cred.get('nome_loja') or ''
        if not nome:
            try:
                with open('webapp_static/pwa/manifest.webmanifest', encoding='utf-8-sig') as f:
                    nome = json.load(f).get('name') or ''
            except Exception:
                nome = ''
        nome = nome or 'RAMON STORE'
    return re.sub(r'\s+', ' ', str(nome)).strip()[:40] or 'Minha loja'


def logo_loja():
    """Logo local da loja (so se existir). Filhos nunca usam a logo da loja principal."""
    opcoes = ['settings/logo_loja.png', 'settings/logo_loja.jpg']
    if not _filho():
        opcoes.append('webapp_static/pwa/logo-256.png')
    return next((p for p in opcoes if os.path.isfile(p)), None)


def _token_ok(token):
    return isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None


def _limpar(db):
    db.execute('DELETE FROM checkouts WHERE criado < ?', (time.time() - RETENCAO,))


# ------------------------------------------------------------------ registro
def registrar(id_pag, uid, valor, copia, expira_min=None, gateway=''):
    """Guarda o Pix e devolve a URL https do checkout, ou None (usar QR no chat)."""
    base = base_publica()
    if not base or not copia:
        return None
    token = secrets.token_urlsafe(32)
    agora = time.time()
    expira_em = agora + float(expira_min) * 60 if expira_min else None
    loja = nome_loja()
    with _db() as db:
        _limpar(db)
        db.execute('INSERT INTO checkouts(token,id_pag,uid,valor,copia,expira_em,criado,loja,gateway) VALUES(?,?,?,?,?,?,?,?,?)',
                   (token, str(id_pag), int(uid), round(float(valor), 2), str(copia), expira_em, agora, loja, gateway))
    if _filho():
        lic = _licenca()
        try:
            _enviar_ao_site(lic, {'acao': 'registrar', 'token': token, 'valor': round(float(valor), 2),
                                  'copia': str(copia), 'expira_em': expira_em, 'loja': loja})
        except Exception as e:
            print(f'[PIX-CHECKOUT] Site do Bot Pai indisponivel ({type(e).__name__}); Pix segue no chat.', flush=True)
            return None
    return base + '/pagar/' + token


def _enviar_ao_site(lic, dados):
    import requests
    corpo = dict(dados, bot_id=lic['bot_id'], segredo=lic['segredo'], runner_id=lic['runner_id'])
    # Mesmo endereco que o filho ja usa para validar a licenca (bot_id/segredo).
    r = requests.post(str(lic['api_url']).rstrip('/') + ROTA_FILHO, json=corpo, timeout=(4, 8))
    r.raise_for_status()
    if not (r.json() or {}).get('ok'):
        raise RuntimeError('recusado')


def atualizar_mensagem(token_ou_url, message_id):
    token = str(token_ou_url or '').rsplit('/', 1)[-1]
    if not _token_ok(token):
        return
    with _db(criar=False) as db:
        if db is not None:
            db.execute('UPDATE checkouts SET message_id=? WHERE token=?', (int(message_id or 0), token))


def marcar(id_pag, status):
    """Chamado pelo verificador do bot: atualiza a pagina (e o site do Bot Pai, no filho)."""
    if status not in STATUS_VALIDOS:
        return
    with _db(criar=False) as db:
        if db is None:
            return
        rows = db.execute("SELECT token FROM checkouts WHERE id_pag=? AND status!='paid'", (str(id_pag),)).fetchall()
        db.execute("UPDATE checkouts SET status=? WHERE id_pag=? AND status!='paid'", (status, str(id_pag)))
    lic = _licenca() if _filho() else None
    if lic and rows:
        def avisar():
            for row in rows:
                try:
                    _enviar_ao_site(lic, {'acao': 'status', 'token': row['token'], 'status': status})
                except Exception as e:
                    print(f'[PIX-CHECKOUT] Falha ao avisar status ao site ({type(e).__name__}).', flush=True)
        threading.Thread(target=avisar, daemon=True).start()


def _pago_no_banco(row):
    if not row['uid']:
        return False
    try:
        import database
        user = database.load_user_data(int(row['uid'])) or {}
        return any(str(p.get('id_pagamento')) == str(row['id_pag']) for p in user.get('pagamentos', []))
    except Exception:
        return False


def publico(token):
    """Dados mostrados na pagina. Somente pelo token; sem uid, id ou dados do cliente."""
    if not _token_ok(token):
        return None
    with _db(criar=False) as db:
        row = db.execute('SELECT * FROM checkouts WHERE token=?', (token,)).fetchone() if db is not None else None
    if row is None or time.time() - row['criado'] > RETENCAO:
        return None
    status = row['status']
    if status != 'paid' and _pago_no_banco(row):
        status = 'paid'
    if status == 'pending' and row['expira_em'] and time.time() > row['expira_em'] + 120:
        status = 'expired'
    restante = max(0, int(row['expira_em'] - time.time())) if row['expira_em'] else None
    return {'valor': row['valor'], 'copia': row['copia'], 'status': status,
            'restante': restante, 'loja': row['loja'] or '',
            'qr': base64.b64encode(qr_png(row['copia'])).decode()}


# ------------------------------------------------------------------ rota dos filhos (site principal)
def _limitar(chave, maximo=120, janela=60):
    agora = time.time()
    with _limites_lock:
        for k in [k for k, v in _limites.items() if not v or agora - v[-1] > janela]:
            _limites.pop(k, None)
        hist = [t for t in _limites.get(chave, []) if agora - t < janela]
        if len(hist) >= maximo:
            raise ErroCheckout('Muitas requisicoes.', 429)
        hist.append(agora)
        _limites[chave] = hist


def receber_filho(d, ip=''):
    """POST /api/pix-checkout/filho no site principal (filho -> Bot Pai)."""
    if not isinstance(d, dict):
        raise ErroCheckout('Envie um objeto JSON.')
    _limitar('ip:' + str(ip), 600)  # no modo --local todos os filhos vem de 127.0.0.1
    bot_id = str(d.get('bot_id') or '').strip().upper()[:40]
    if not bot_id:
        raise ErroCheckout('Bot invalido.', 403)
    _limitar('bot:' + bot_id)
    import botpai_servidor
    lic = botpai_servidor.licenca({'bot_id': bot_id, 'segredo': d.get('segredo'), 'runner_id': d.get('runner_id')})
    if not lic.get('valido'):
        raise ErroCheckout('Bot sem licenca ativa.', 403)
    token = d.get('token')
    if not _token_ok(token):
        raise ErroCheckout('Token invalido.')
    if d.get('acao') == 'registrar':
        try:
            valor = round(float(d.get('valor')), 2)
        except (TypeError, ValueError):
            raise ErroCheckout('Valor invalido.')
        copia = d.get('copia')
        if not (0 < valor <= 100000) or not isinstance(copia, str) or not (10 <= len(copia) <= 1000) \
                or not copia.isprintable():
            raise ErroCheckout('Dados do Pix invalidos.')
        agora = time.time()
        expira = d.get('expira_em')
        expira = float(expira) if isinstance(expira, (int, float)) and agora < float(expira) < agora + 2 * 86400 else None
        loja = re.sub(r'\s+', ' ', str(d.get('loja') or lic.get('nome_loja') or '')).strip()[:40]
        with _db() as db:
            _limpar(db)
            atual = db.execute('SELECT origem FROM checkouts WHERE token=?', (token,)).fetchone()
            if atual is not None:
                if atual['origem'] != bot_id:
                    raise ErroCheckout('Token em uso.', 409)
                return {'ok': True}
            db.execute('INSERT INTO checkouts(token,id_pag,uid,valor,copia,expira_em,criado,loja,gateway,origem) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)', (token, '', None, valor, copia, expira, agora, loja, 'filho', bot_id))
        return {'ok': True}
    if d.get('acao') == 'status':
        status = d.get('status')
        if status not in STATUS_VALIDOS:
            raise ErroCheckout('Status invalido.')
        with _db(criar=False) as db:
            n = db.execute("UPDATE checkouts SET status=? WHERE token=? AND origem=? AND status!='paid'",
                           (status, token, bot_id)).rowcount if db is not None else 0
        return {'ok': bool(n) or status == 'paid'}
    raise ErroCheckout('Acao invalida.')


# ------------------------------------------------------------------ imagens
def qr_png(copia, box=10):
    import qrcode
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=box, border=4)
    qr.add_data(copia)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image(fill_color='black', back_color='white').convert('RGB').save(buf, format='PNG')
    return buf.getvalue()


def _fonte(tamanho, negrito=True):
    from PIL import ImageFont
    nomes = (['arialbd.ttf', 'DejaVuSans-Bold.ttf', 'LiberationSans-Bold.ttf'] if negrito
             else ['arial.ttf', 'DejaVuSans.ttf', 'LiberationSans-Regular.ttf'])
    pastas = ['', 'C:/Windows/Fonts/', '/usr/share/fonts/truetype/dejavu/', '/usr/share/fonts/truetype/liberation/',
              '/usr/share/fonts/TTF/', '/usr/share/fonts/dejavu/', '/Library/Fonts/']
    for nome in nomes:
        for pasta in pastas:
            try:
                return ImageFont.truetype(pasta + nome, tamanho)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=tamanho)
    except TypeError:
        return ImageFont.load_default()


def _texto_central(draw, y, texto, fonte, cor, largura, sombra=None):
    caixa = draw.textbbox((0, 0), texto, font=fonte)
    x = (largura - (caixa[2] - caixa[0])) // 2 - caixa[0]
    if sombra:
        draw.text((x + 3, y + 3), texto, font=fonte, fill=sombra)
    draw.text((x, y), texto, font=fonte, fill=cor)
    return caixa[3] - caixa[1]


def _caber(draw, texto, tamanho, largura_max, negrito=True):
    while tamanho > 14:
        fonte = _fonte(tamanho, negrito)
        caixa = draw.textbbox((0, 0), texto, font=fonte)
        if caixa[2] - caixa[0] <= largura_max:
            return fonte
        tamanho -= 2
    return _fonte(tamanho, negrito)


def _formatar_brl(valor):
    texto = f'{float(valor):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return 'R$ ' + texto


def imagem(copia, valor, loja=None, logo=None, com_botao=True):
    """PNG de Ano-Novo: noite com fogos, confete dourado, cidade, QR (correcao H) no cartao branco e valor."""
    import math
    import random
    from PIL import Image, ImageDraw, ImageFilter
    loja = (loja or nome_loja()).upper()
    s = 2  # desenha em 2x e reduz (bordas suaves)
    W, H = 900 * s, 1300 * s
    rnd = random.Random(len(copia) * 7919 + int(round(float(valor) * 100)))
    ouro, champanhe = (246, 200, 76), (255, 232, 170)

    # Fundo: noite azul -> roxo -> brilho quente da cidade
    fundo = Image.new('RGB', (1, 256))
    for i in range(256):
        t = i / 255
        fundo.putpixel((0, i), (int(9 + 44 * t), int(10 + 12 * t), int(38 + 24 * t)))
    img = fundo.resize((W, H)).convert('RGBA')

    q = 4  # camadas de brilho em 1/4 da resolucao (bem mais rapido)

    def brilho(desenhar, raio):
        camada = Image.new('RGBA', (W // q, H // q), (0, 0, 0, 0))
        desenhar(ImageDraw.Draw(camada))
        camada = camada.filter(ImageFilter.GaussianBlur(raio / q)).resize((W, H), Image.BILINEAR)
        img.alpha_composite(camada)

    m = 34 * s

    noite = img.copy()

    # Fogos: raios com pontas de luz (nos cantos, longe do QR e dos textos)
    fogos = [(120, 330, 105, (255, 92, 122)), (790, 300, 120, ouro), (95, 640, 80, (92, 200, 255)),
             (812, 690, 88, (190, 120, 255)), (112, 942, 60, ouro), (790, 950, 64, (255, 92, 122))]
    raios = []
    for fx, fy, raio, cor in fogos:
        n = 18
        giro = rnd.random()
        for k in range(n):
            ang = 2 * math.pi * (k + giro) / n
            tam = raio * (1 if k % 2 else .68)
            raios.append((fx * s, fy * s, ang, tam * s, cor))

    def rastro(g, esc, largura, alfa, ponta):
        for x, y, ang, tam, cor in raios:
            c, sn = math.cos(ang), math.sin(ang)
            cai = tam * .10  # as pontas caem um pouco
            g.line(((x + c * tam * .22) / esc, (y + sn * tam * .22) / esc, (x + c * tam) / esc, (y + sn * tam + cai) / esc),
                   fill=cor + (alfa,), width=max(1, int(largura / esc)))
            px, py = (x + c * tam) / esc, (y + sn * tam + cai) / esc
            g.ellipse((px - ponta / esc, py - ponta / esc, px + ponta / esc, py + ponta / esc), fill=champanhe + (min(255, alfa + 40),))

    brilho(lambda g: rastro(g, q, 12 * s, 210, 9 * s), 9 * s)
    rastro(ImageDraw.Draw(img, 'RGBA'), 1, 3 * s, 215, 3 * s)

    # Cidade iluminada no rodape
    d = ImageDraw.Draw(img, 'RGBA')
    base = H - m
    x = m
    while x < W - m:
        larg = rnd.randrange(38, 74) * s
        alt = rnd.randrange(46, 112) * s
        fim = min(x + larg, W - m)
        d.rectangle((x, base - alt, fim, base), fill=(13, 10, 34, 255))
        for jx in range(int(x + 9 * s), int(fim - 10 * s), 15 * s):
            for jy in range(int(base - alt + 11 * s), int(base - 10 * s), 18 * s):
                if rnd.random() < .5:
                    d.rectangle((jx, jy, jx + 5 * s, jy + 8 * s), fill=champanhe + (rnd.randrange(110, 220),))
        x = fim

    # Confete e estrelas
    cores = [ouro, champanhe, (255, 92, 122), (92, 200, 255), (190, 120, 255), (255, 255, 255)]
    for _ in range(150):
        x, y = rnd.randrange(m, W - m), rnd.randrange(m, H - 170 * s)
        if 140 * s < x < W - 140 * s and (y > 880 * s or 115 * s < y < 250 * s):
            continue  # nada sobre o nome da loja, o valor e as instrucoes
        cor = rnd.choice(cores)
        if rnd.random() < .45:
            r = rnd.choice([1, 1, 2]) * s
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, rnd.randrange(90, 220)))
        else:
            ang, a, b = rnd.random() * math.pi, rnd.randrange(5, 9) * s, rnd.randrange(2, 4) * s
            c, sn = math.cos(ang), math.sin(ang)
            d.polygon([(x + c * u - sn * v, y + sn * u + c * v) for u, v in ((-a, -b), (a, -b), (a, b), (-a, b))],
                      fill=cor + (rnd.randrange(150, 235),))

    # Nada do desenho passa para fora da moldura
    fora = Image.new('L', (W, H), 255)
    ImageDraw.Draw(fora).rounded_rectangle((m, m, W - m, H - m), radius=56 * s, fill=0)
    img.paste(noite, (0, 0), fora)

    # Moldura dourada com brilho
    brilho(lambda g: g.rounded_rectangle((m // q, m // q, (W - m) // q, (H - m) // q), radius=56 * s // q,
                                         outline=ouro + (255,), width=10 * s // q), 14 * s)
    d = ImageDraw.Draw(img, 'RGBA')
    d.rounded_rectangle((m, m, W - m, H - m), radius=56 * s, outline=ouro + (255,), width=5 * s)
    d.rounded_rectangle((m + 14 * s, m + 14 * s, W - m - 14 * s, H - m - 14 * s), radius=46 * s,
                        outline=(255, 255, 255, 90), width=2 * s)

    def taca(cx, cy, graus):
        # taca de champanhe inclinada para o centro, como num brinde
        c, sn = math.cos(math.radians(graus)), math.sin(math.radians(graus))

        def p(u, v):
            return (cx + (c * u - sn * v) * s, cy + (sn * u + c * v) * s)
        d.polygon([p(-11, -22), p(11, -22), p(7, 12), p(0, 19), p(-7, 12)], fill=ouro + (255,))
        d.line([p(-13, -40), p(-11, -22), p(-7, 12), p(0, 19), p(7, 12), p(11, -22), p(13, -40), p(-13, -40)],
               fill=(255, 255, 255, 235), width=3 * s, joint='curve')
        d.line([p(0, 19), p(0, 44)], fill=(255, 255, 255, 235), width=3 * s)
        d.line([p(-13, 44), p(13, 44)], fill=(255, 255, 255, 235), width=4 * s)
        for u, v, r in ((-3, -10, 2), (4, -2, 2), (0, 6, 1.6), (3, -30, 2), (-5, -47, 2.4)):
            bx, by = p(u, v)
            d.ellipse((bx - r * s, by - r * s, bx + r * s, by + r * s), fill=(255, 255, 255, 230))

    taca(m + 74 * s, m + 112 * s, 16)
    taca(W - m - 74 * s, m + 112 * s, -16)

    # Titulo
    y = m + 92 * s
    fonte_loja = _caber(d, loja, 64 * s, W - 2 * m - 220 * s)
    alt = _texto_central(d, y, loja, fonte_loja, (255, 255, 255, 255), W, sombra=(0, 0, 0, 150))
    y += alt + 22 * s
    sub = 'PAGAMENTO VIA PIX  •  FELIZ 2027'
    _texto_central(d, y, sub, _fonte(26 * s), ouro + (255,), W)
    y += 58 * s

    # Cartao branco (o QR entra depois, em 1x, para os modulos ficarem nitidos)
    lado = 560 * s
    pad = 22 * s
    cx0 = (W - lado) // 2 - pad
    caixa_sombra = [v / q for v in (cx0 + 8 * s, y + 14 * s, cx0 + lado + 2 * pad + 8 * s, y + lado + 2 * pad + 14 * s)]
    brilho(lambda g: g.rounded_rectangle(caixa_sombra, radius=36 * s / q, fill=(0, 0, 0, 140)), 12 * s)
    d = ImageDraw.Draw(img, 'RGBA')
    d.rounded_rectangle((cx0, y, cx0 + lado + 2 * pad, y + lado + 2 * pad), radius=36 * s, fill=(255, 255, 255, 255),
                        outline=ouro + (255,), width=6 * s)
    area_qr = ((cx0 + pad) // s, (y + pad) // s, lado // s)
    # estrela dourada no topo do cartao
    lx, ly = W // 2, y
    d.polygon([(lx + math.sin(k * math.pi / 5) * (27 if k % 2 == 0 else 12) * s,
                ly - math.cos(k * math.pi / 5) * (27 if k % 2 == 0 else 12) * s) for k in range(10)],
              fill=ouro + (255,), outline=(120, 78, 10, 255))
    y += lado + 2 * pad + 34 * s

    # Valor
    alt = _texto_central(d, y, _formatar_brl(valor), _fonte(92 * s), (255, 255, 255, 255), W, sombra=(0, 0, 0, 160))
    y += alt + 34 * s
    _texto_central(d, y, 'Abra o app do banco  >  Pix  >  Ler QR Code', _fonte(28 * s, False), (226, 222, 240, 255), W)
    y += 44 * s
    linha = 'ou toque em  Abrir tela de pagamento' if com_botao else 'ou use o Pix copia e cola da mensagem'
    _texto_central(d, y, linha, _fonte(28 * s), champanhe + (255,), W)

    final = img.convert('RGB').resize((W // s, H // s), Image.LANCZOS)
    _colar_qr(final, copia, area_qr, logo)
    buf = io.BytesIO()
    final.save(buf, format='PNG')
    return buf.getvalue()


def _colar_qr(final, copia, area, logo):
    import qrcode
    from PIL import Image, ImageDraw
    x0, y0, lado = area
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=1, border=4)
    qr.add_data(copia)
    qr.make(fit=True)
    matriz = qr.get_matrix()  # inclui a zona de silencio (border=4)
    n = len(matriz)
    box = max(1, lado // n)
    tam = n * box
    ox, oy = x0 + (lado - tam) // 2, y0 + (lado - tam) // 2
    d = ImageDraw.Draw(final)
    d.rectangle((ox, oy, ox + tam - 1, oy + tam - 1), fill=(255, 255, 255))
    for r, linha in enumerate(matriz):
        for c, cheio in enumerate(linha):
            if cheio:
                d.rectangle((ox + c * box, oy + r * box, ox + (c + 1) * box - 1, oy + (r + 1) * box - 1), fill=(0, 0, 0))
    if not logo:
        return
    try:
        lg = Image.open(logo).convert('RGBA')
        # Logo em ~4% da area do QR (largura 20%): a correcao H recupera ate ~30%.
        alvo = int((tam - 8 * box) * 0.2)
        lg.thumbnail((alvo, alvo), Image.LANCZOS)
        caixa = max(lg.size) + 2 * max(4, box // 2)
        bx, by = ox + (tam - caixa) // 2, oy + (tam - caixa) // 2
        d.rounded_rectangle((bx, by, bx + caixa, by + caixa), radius=caixa // 6, fill=(255, 255, 255))
        mask = Image.new('L', lg.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, lg.size[0] - 1, lg.size[1] - 1), radius=max(2, lg.size[0] // 7), fill=255)
        from PIL import ImageChops
        alpha = ImageChops.multiply(lg.getchannel('A'), mask)
        final.paste(lg.convert('RGB'), (bx + (caixa - lg.size[0]) // 2, by + (caixa - lg.size[1]) // 2), alpha)
    except Exception:
        pass


# ------------------------------------------------------------------ mensagem do bot
def legenda(valor, id_pag, copia, expira_min=None, loja=None):
    e = html.escape
    partes = [f'🎆 <b>{e(loja or nome_loja())} · Pix gerado</b>', '',
              f'💰 <b>Valor:</b> <code>{e(_formatar_brl(valor))}</code>']
    if expira_min:
        partes.append(f'⏱ <b>Expira em:</b> <code>{e(str(expira_min))} minutos</code>')
    partes += [f'✨ <b>ID da compra:</b> <code>{e(str(id_pag))}</code>', '',
               '📲 Toque em <b>✨ Abrir tela de pagamento</b> para ver o QR Code e copiar o código Pix.']
    copia_txt = ['', '💎 <b>Pix copia e cola:</b>', f'<code>{e(str(copia))}</code>']
    fim = ['', '🎁 Assim que o pagamento cair, seu saldo é liberado automaticamente.']
    texto = '\n'.join(partes + copia_txt + fim)
    # Legenda de foto: limite de 1024 caracteres no Telegram.
    return texto if len(texto) <= 1000 else '\n'.join(partes + fim)


def teclado(url, privado=True, texto_aguardando=None, extras=None):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
    linhas = []
    if url:
        linhas.append([InlineKeyboardButton(BOTAO_ABRIR, web_app=WebAppInfo(url)) if privado
                       else InlineKeyboardButton(BOTAO_ABRIR, url=url)])
    linhas += [list(l) for l in (extras or [])]
    linhas.append([InlineKeyboardButton(texto_aguardando or BOTAO_AGUARDANDO, callback_data='aguardando')])
    return InlineKeyboardMarkup(linhas)


def enviar(bot, chat_id, valor, id_pag, copia, *, uid=None, expira_min=None, legenda_fallback=None,
           qr_bytes=None, privado=True, gateway='', url_checkout=None, texto_aguardando=None,
           teclado_fallback=None, id_exibir=None):
    """Manda UMA mensagem do Pix e devolve (mensagem_enviada, url_do_checkout ou None).

    Com site https: foto de Ano-Novo + legenda curta + botao Mini App + Aguardando.
    Sem site: o comportamento antigo (foto + legenda com copia e cola), so que com a arte de Ano-Novo.
    """
    url = url_checkout
    if not url:
        try:
            url = registrar(id_pag, uid if uid is not None else chat_id, valor, copia, expira_min, gateway)
        except Exception as e:
            print(f'[PIX-CHECKOUT] Checkout indisponivel ({type(e).__name__}); usando QR no chat.', flush=True)
            url = None
    loja = nome_loja()
    try:
        foto = imagem(copia, valor, loja, logo_loja(), com_botao=bool(url))
    except Exception as e:
        print(f'[PIX-CHECKOUT] Falha ao desenhar QR de Ano-Novo ({type(e).__name__}); usando QR simples.', flush=True)
        foto = qr_bytes or qr_png(copia)
    if url:
        caption = legenda(valor, id_exibir or id_pag, copia, expira_min, loja)
        markup = teclado(url, privado, texto_aguardando)
    else:
        caption = legenda_fallback or legenda(valor, id_exibir or id_pag, copia, expira_min, loja)
        markup = teclado_fallback or teclado(None, privado, texto_aguardando)
    sent = bot.send_photo(chat_id, io.BytesIO(foto), caption=caption, parse_mode='HTML', reply_markup=markup)
    if url and not url_checkout:
        try:
            atualizar_mensagem(url, getattr(sent, 'message_id', 0))
        except Exception:
            pass
    return sent, url
