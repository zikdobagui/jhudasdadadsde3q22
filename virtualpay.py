"""Virtual Pay v2: Pix e checkout local com links aleatórios persistentes."""
from contextlib import contextmanager
import base64
import io
import json
import os
import secrets
import re
import sqlite3
import time
from decimal import Decimal
from urllib.parse import urlsplit
import requests

DB_PATH = 'database/virtualpay.db'
BASE_URL = 'https://api.virtualpay.online/v2'


def config():
    with open('settings/credenciais.json', encoding='utf-8-sig') as f:
        return json.load(f).get('gateway_pagamento', {}).get('virtualpay', {})


def _headers():
    c = config()
    if not c.get('client_id') or not c.get('client_secret'):
        raise ValueError('Configure Client ID e Client Secret da VirtualPay no painel.')
    return {'x-client-id': c['client_id'], 'x-client-secret': c['client_secret'], 'Accept': 'application/json'}


@contextmanager
def _db():
    os.makedirs(os.path.dirname(DB_PATH) or '.', exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS checkouts (token TEXT PRIMARY KEY, id TEXT UNIQUE, uid INTEGER, amount REAL, copia TEXT, criado REAL, message_id INTEGER DEFAULT 0, status TEXT DEFAULT 'pending')")
    # Serialize migrations across HTTP and verifier threads.
    db.execute('BEGIN IMMEDIATE')
    columns = {r[1] for r in db.execute('PRAGMA table_info(checkouts)')}
    for name, definition in [('card_id', 'TEXT'), ('card_state', "TEXT DEFAULT 'none'")]:
        if name not in columns:
            db.execute(f'ALTER TABLE checkouts ADD COLUMN {name} {definition}')
    try:
        with db:
            yield db
    finally:
        db.close()


def criar(valor, uid):
    amount = Decimal(str(valor)).quantize(Decimal('0.01'))
    if not amount.is_finite() or amount < 1:
        raise ValueError('O valor mínimo da VirtualPay é R$ 1,00.')
    # Depósitos não têm idempotência: nunca repetir POST automaticamente.
    import qrcode
    r = requests.post(BASE_URL + '/transactions', headers=_headers(), json={
        'type': 'deposit', 'payment_method': 'pix', 'amount': float(amount),
        'description': 'Recarga de saldo', 'reference': secrets.token_hex(16)}, timeout=30)
    if not r.ok:
        raise RuntimeError(f'VirtualPay: não foi possível criar a cobrança (HTTP {r.status_code}).')
    d = r.json()
    if not d.get('id') or not d.get('copy_paste'):
        raise RuntimeError('VirtualPay não retornou os dados do Pix. Consulte o painel antes de tentar novamente.')
    token = secrets.token_urlsafe(32)
    ident = 'virtualpay_' + str(d['id'])
    with _db() as db:
        db.execute('INSERT INTO checkouts(token,id,uid,amount,copia,criado) VALUES(?,?,?,?,?,?)',
                   (token, ident, int(uid), float(amount), d['copy_paste'], time.time()))
    return {'gateway': 'virtualpay', 'id_pag': ident, 'pix_copia_cola': d['copy_paste'],
            'qr_bytes': qr_png(d['copy_paste']), 'checkout_url': checkout_url(token)}


def checkout_url(token):
    # Loja filha não tem site próprio: o Pix vai pelo checkout geral (pix_checkout),
    # servido pelo site do Bot Pai; o cartão exige as credenciais do próprio filho.
    if os.environ.get('BOTPAI_FILHO') == '1':
        return None
    import webapp
    url = (webapp.url_publica() or '').rstrip('/')
    parts = urlsplit(url)
    return url + '/pagar/' + token if parts.scheme == 'https' and parts.netloc else None


def qr_png(copia):
    import qrcode
    buf = io.BytesIO()
    qrcode.make(copia).save(buf, format='PNG')
    return buf.getvalue()


def _consultar_transacao(raw, valor, tipo, metodo, reference=None):
    r = requests.get(BASE_URL + '/transactions/' + raw, headers=_headers(), timeout=20)
    r.raise_for_status()
    d = r.json()
    if str(d.get('id')) != raw or d.get('type') != tipo or d.get('payment_method') != metodo or d.get('currency') != 'BRL' or Decimal(str(d.get('amount'))) != Decimal(str(valor)):
        raise ValueError('VirtualPay: os dados da transacao nao correspondem a cobranca.')
    if reference is not None and d.get('reference') != reference:
        raise ValueError('VirtualPay: referencia de cobranca divergente.')
    return d.get('status', '')


def consultar(ident, valor):
    raw = ident.removeprefix('virtualpay_')
    pix_status = _consultar_transacao(raw, valor, 'deposit', 'pix')
    if pix_status == 'paid':
        return pix_status
    with _db() as db:
        row = db.execute('SELECT card_id,card_state FROM checkouts WHERE id=?', (ident,)).fetchone()
        if row and row['card_state'] == 'none' and pix_status in ('expired','canceled','denied','refund'):
            # A terminal Pix result closes card submission before releasing the DB lock.
            db.execute('UPDATE checkouts SET status=? WHERE id=?', (pix_status,ident))
    if row and row['card_id']:
        return _consultar_transacao(row['card_id'], valor, 'charge', 'credit_card', ident)
    if row and row['card_state'] != 'none':
        return 'in_process'
    return pix_status


class ErroCartao(Exception):
    def __init__(self, mensagem, status=400):
        super().__init__(mensagem)
        self.status = status


def _checkout(token):
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        return None
    with _db() as db:
        return db.execute('SELECT * FROM checkouts WHERE token=?', (token,)).fetchone()


def _dados_cartao(dados):
    if not isinstance(dados, dict):
        raise ErroCartao('Dados de pagamento invalidos.')
    def campo(obj, chave, minimo=1, maximo=150, pattern=None):
        value = obj.get(chave)
        if not isinstance(value, str):
            raise ErroCartao('Preencha os dados do titular, cartao e endereco.')
        value = value.strip()
        if not minimo <= len(value) <= maximo or (pattern and not re.fullmatch(pattern, value)):
            raise ErroCartao('Confira os dados do titular, cartao e endereco.')
        return value
    payload = {k: campo(dados, k, *spec) for k, spec in {
        'name': (3,150), 'document': (11,14,r'(?:[0-9]{11}|[0-9]{14})'),
        'card_number': (13,19,r'[0-9]{13,19}'), 'card_cvv': (3,4,r'[0-9]{3,4}'),
        'card_expiry': (5,7,r'(?:0[1-9]|1[0-2])/(?:[0-9]{2}|[0-9]{4})'),
        'card_holder_name': (3,100)}.items()}
    from datetime import datetime
    month, year = payload['card_expiry'].split('/')
    year = int(year) + (2000 if len(year) == 2 else 0)
    now = datetime.now()
    if (year, int(month)) < (now.year, now.month):
        raise ErroCartao('Confira a validade do cartao.')
    address = dados.get('address')
    if not isinstance(address, dict):
        raise ErroCartao('Preencha o endereco de cobranca.')
    payload['address'] = {k: campo(address,k,*spec) for k,spec in {
        'street':(3,150), 'number':(1,20), 'neighborhood':(2,150),
        'city':(2,150), 'state':(2,2,r'[A-Z]{2}'),
        'postal_code':(8,9,r'[0-9]{5}-?[0-9]{3}')}.items()}
    # Uma parcela: nenhum valor ou parcelamento fornecido pelo navegador e confiado.
    payload['installments'] = 1
    return payload


def pagar_cartao(token, dados):
    row = _checkout(token)
    if row is None:
        raise ErroCartao('Pagamento nao encontrado.', 404)
    if time.time()-row['criado'] > 86400 or row['status'] not in ('pending','in_process','in_analysis'):
        raise ErroCartao('Cobranca encerrada. Consulte o bot.', 409)
    if row['card_state'] != 'none':
        raise ErroCartao('Ja existe uma tentativa de cartao. Aguarde a confirmacao ou consulte o suporte.', 409)
    payload = _dados_cartao(dados)
    # Check payment with the operator before submitting another method.
    try:
        if consultar(row['id'], row['amount']) == 'paid':
            raise ErroCartao('Este pagamento ja foi recebido. Aguarde o saldo no bot.', 409)
    except ErroCartao:
        raise
    except Exception:
        raise ErroCartao('Nao foi possivel consultar o pagamento. Tente mais tarde.', 503) from None
    headers = _headers()
    with _db() as db:
        updated = db.execute("UPDATE checkouts SET card_state='submitting' WHERE token=? AND card_state='none' AND status IN ('pending','in_process','in_analysis')", (token,)).rowcount
    if not updated:
        raise ErroCartao('Pagamento ja enviado. Aguarde a confirmacao.',409)
    payload.update(type='charge', payment_method='credit_card', amount=row['amount'],
                   description='Recarga de saldo', reference=row['id'])
    # No retries: the documented API provides no idempotency guarantee for charges.
    try:
        response = requests.post(BASE_URL+'/transactions',headers=headers,json=payload,timeout=30)
        if not response.ok:
            raise ValueError('charge_not_confirmed')
        result = response.json()
        import uuid
        card_id = str(uuid.UUID(str(result.get('id'))))
        if card_id == row['id'].removeprefix('virtualpay_'):
            raise ValueError('invalid_charge_id')
    except Exception:
        with _db() as db:
            db.execute("UPDATE checkouts SET card_state='uncertain' WHERE token=?",(token,))
        raise ErroCartao('Nao foi possivel confirmar a tentativa. Nao envie novamente: consulte o suporte antes de pagar por outro meio.', 409) from None
    finally:
        payload.clear()
    with _db() as db:
        db.execute("UPDATE checkouts SET card_id=?,card_state='submitted' WHERE token=?",(card_id,token))
    # Do not credit from POST response. Existing verifier validates GET and credits
    # using the same parent id as Pix, so either method can credit the order once.
    return {'status':'processing'}


def atualizar(ident, status=None, message_id=None):
    with _db() as db:
        if status is not None:
            db.execute('UPDATE checkouts SET status=? WHERE id=?', (status, ident))
        if message_id is not None:
            db.execute('UPDATE checkouts SET message_id=? WHERE id=?', (message_id, ident))


def publico(token):
    row = _checkout(token)
    if row is None:
        return None
    # Somente leitura: visitar o link nunca cria cobrança nem credita saldo.
    import database
    user = database.load_user_data(row['uid']) or {}
    paid = any(str(p.get('id_pagamento')) == row['id'] for p in user.get('pagamentos', []))
    try:
        import pix_checkout
        loja = pix_checkout.nome_loja()
    except Exception:
        loja = ''
    return {'valor': row['amount'], 'copia': row['copia'], 'cartao': row['card_state'], 'loja': loja,
            'qr': base64.b64encode(qr_png(row['copia'])).decode(),
            'status': 'paid' if paid else ('verification_timeout' if time.time()-row['criado'] > 86400 else row['status'])}


def teclado(url, privado=True):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
    if url:
        button = InlineKeyboardButton('💳 Pagar', web_app=WebAppInfo(url)) if privado else InlineKeyboardButton('💳 Pagar', url=url)
        return InlineKeyboardMarkup([[button]])
    return InlineKeyboardMarkup([[InlineKeyboardButton('⏳ Aguardando pagamento', callback_data='aguardando')]])


def enviar(message, valor, g):
    bot = g['bot']
    # Falhar antes de criar um depósito se não houver usuário registrado.
    import database
    if not database.load_user_data(message.chat.id):
        bot.send_message(message.chat.id, 'Use /start antes de gerar o pagamento.')
        return
    try:
        r = criar(valor, message.chat.id)
    except requests.Timeout:
        bot.send_message(message.chat.id, 'A operadora demorou para responder. Consulte o suporte antes de gerar outra cobrança.')
        return
    except Exception:
        bot.send_message(message.chat.id, 'Não foi possível criar o pagamento VirtualPay. Tente novamente mais tarde ou fale com o suporte.')
        return
    import pix_checkout
    from html import escape
    fallback = f"💳 <b>Pix de R$ {valor:.2f}</b>\n\n<code>{escape(r['pix_copia_cola'])}</code>\n\nA confirmação é automática."
    try:
        aguardando = g['api'].Botoes.aguardando_pagamento()
    except Exception:
        aguardando = None
    # Uma mensagem: QR de Ano-Novo + "Abrir tela de pagamento" (Pix ou cartão na página da VirtualPay).
    sent, _ = pix_checkout.enviar(bot, message.chat.id, valor, r['id_pag'], r['pix_copia_cola'],
                                  legenda_fallback=fallback, qr_bytes=r['qr_bytes'],
                                  privado=getattr(message.chat, 'type', 'private') == 'private',
                                  gateway='virtualpay', url_checkout=r['checkout_url'], texto_aguardando=aguardando)
    atualizar(r['id_pag'], message_id=sent.message_id)
    import threading
    threading.Thread(target=g['verificar_pagamento'], args=(message.chat.id, r['id_pag'], valor, sent.message_id), daemon=True).start()


def retomar(g):
    import threading
    with _db() as db:
        rows = db.execute("SELECT * FROM checkouts WHERE status IN ('pending','in_process','in_analysis','paid') AND criado>?", (time.time()-86400,)).fetchall()
    import database
    for row in rows:
        user = database.load_user_data(row['uid']) or {}
        if any(str(p.get('id_pagamento')) == row['id'] for p in user.get('pagamentos', [])):
            continue
        threading.Thread(target=g['verificar_pagamento'], args=(row['uid'], row['id'], row['amount'], row['message_id']), daemon=True).start()
