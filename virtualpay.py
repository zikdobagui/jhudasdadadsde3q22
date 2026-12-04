"""Virtual Pay v2: Pix e checkout local com links aleatórios persistentes."""
from contextlib import contextmanager
import base64
import io
import json
import os
import secrets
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
    import webapp
    url = (webapp.url_publica() or '').rstrip('/')
    parts = urlsplit(url)
    return url + '/pagar/' + token if parts.scheme == 'https' and parts.netloc else None


def qr_png(copia):
    import qrcode
    buf = io.BytesIO()
    qrcode.make(copia).save(buf, format='PNG')
    return buf.getvalue()


def consultar(ident, valor):
    raw = ident.removeprefix('virtualpay_')
    r = requests.get(BASE_URL + '/transactions/' + raw, headers=_headers(), timeout=20)
    r.raise_for_status()
    d = r.json()
    if str(d.get('id')) != raw or d.get('type') != 'deposit' or d.get('payment_method') != 'pix' or d.get('currency') != 'BRL' or Decimal(str(d.get('amount'))) != Decimal(str(valor)):
        raise ValueError('VirtualPay: os dados da transação não correspondem à cobrança.')
    return d.get('status', '')


def atualizar(ident, status=None, message_id=None):
    with _db() as db:
        if status is not None:
            db.execute('UPDATE checkouts SET status=? WHERE id=?', (status, ident))
        if message_id is not None:
            db.execute('UPDATE checkouts SET message_id=? WHERE id=?', (message_id, ident))


def publico(token):
    if len(token) != 43 or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in token):
        return None
    with _db() as db:
        row = db.execute('SELECT * FROM checkouts WHERE token=?', (token,)).fetchone()
    if row is None:
        return None
    # Somente leitura: visitar o link nunca cria cobrança nem credita saldo.
    import database
    user = database.load_user_data(row['uid']) or {}
    paid = any(str(p.get('id_pagamento')) == row['id'] for p in user.get('pagamentos', []))
    return {'valor': row['amount'], 'copia': row['copia'],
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
    keyboard = teclado(r['checkout_url'], getattr(message.chat, 'type', 'private') == 'private')
    caption = f"💳 <b>Pagamento de R$ {valor:.2f}</b>\n\nToque em Pagar para abrir o Pix. A confirmação é automática."
    if r['checkout_url']:
        sent = bot.send_message(message.chat.id, caption, parse_mode='HTML', reply_markup=keyboard)
    else:
        caption = f"💳 <b>Pix de R$ {valor:.2f}</b>\n\n<code>{r['pix_copia_cola']}</code>\n\nA confirmação é automática."
        sent = bot.send_photo(message.chat.id, io.BytesIO(r['qr_bytes']), caption=caption, parse_mode='HTML', reply_markup=keyboard)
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
