"""NexGet: cobranças exclusivamente Pix e consulta autenticada de status."""
import io
import json
import sqlite3
import uuid
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import quote
import requests

BASE_URL = 'https://api.nexget.com.br/api/v1'
DB_PATH = 'database/nexget.db'


def config():
    with open('settings/credenciais.json', encoding='utf-8-sig') as f:
        return json.load(f).get('gateway_pagamento', {}).get('nexget', {})


def _headers():
    c = config()
    if not c.get('authorization') or not c.get('api_secret'):
        raise ValueError('Configure Authorization e X-API-Secret da NexGet.')
    return {'Authorization': c['authorization'], 'X-API-Secret': c['api_secret'], 'Accept': 'application/json'}


@contextmanager
def _db():
    import os
    os.makedirs('database', exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS charges (id TEXT PRIMARY KEY, uid INTEGER, amount TEXT, copia TEXT, status TEXT DEFAULT 'pending', message_id INTEGER DEFAULT 0)")
            db.execute('CREATE TABLE IF NOT EXISTS payers (uid INTEGER PRIMARY KEY, data TEXT)')
            yield db
    finally:
        db.close()


def salvar_pagador(uid, texto):
    import re
    partes = [x.strip() for x in texto.split('|')]
    if len(partes) != 4:
        raise ValueError('Envie Nome completo | CPF ou CNPJ | email | telefone com DDD')
    nome, documento, email, telefone = partes
    documento = re.sub(r'\D', '', documento)
    telefone = re.sub(r'\D', '', telefone)
    if len(nome) < 3 or len(documento) not in (11, 14) or '@' not in email or not 10 <= len(telefone) <= 13:
        raise ValueError('Confira nome, documento, email e telefone.')
    data = dict(debtor_name=nome, debtor_document_number=documento, email=email, phone=telefone)
    with _db() as db:
        db.execute('INSERT OR REPLACE INTO payers VALUES (?,?)', (int(uid), json.dumps(data)))


def criar(valor, uid):
    amount = Decimal(str(valor))
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('.01')):
        raise ValueError('Valor Pix inválido.')
    headers = _headers()
    with _db() as db:
        row = db.execute('SELECT data FROM payers WHERE uid=?', (int(uid),)).fetchone()
    if not row:
        raise ValueError('Cadastre os dados do pagador pelo comando /pix no bot antes de gerar pelo site.')
    payload = json.loads(row['data'])
    payload.update(amount=float(amount), method_pay='pix')
    headers['Idempotency-Key'] = str(uuid.uuid4())
    # Sem repetição automática de POST: uma resposta perdida pode representar cobrança criada.
    r = requests.post(BASE_URL + '/pix/qrcodes', headers=headers, json=payload, timeout=30)
    r.raise_for_status()
    body = r.json()
    d = body.get('transaction') or {}
    copia = d.get('qrcode') or d.get('qr_code')
    if body.get('status') != 'success' or not d.get('id') or not isinstance(copia, str) or not copia:
        raise ValueError('Resposta NexGet sem os dados da cobrança.')
    if Decimal(str(d.get('amount'))) != amount:
        raise ValueError('Valor retornado pela NexGet divergente.')
    ident = 'nexget_' + str(d['id'])
    with _db() as db:
        db.execute('INSERT INTO charges(id,uid,amount,copia) VALUES(?,?,?,?)', (ident, int(uid), str(amount), copia))
    import qrcode
    buf = io.BytesIO()
    qrcode.make(copia).save(buf, format='PNG')
    return dict(gateway='nexget', id_pag=ident, pix_copia_cola=copia, qr_bytes=buf.getvalue())


def atualizar(ident, **fields):
    if not fields or not set(fields) <= {'message_id', 'status'}:
        raise ValueError('Campos inválidos')
    with _db() as db:
        db.execute('UPDATE charges SET ' + ','.join(k+'=?' for k in fields) + ' WHERE id=?', (*fields.values(), ident))


def consultar(ident, valor):
    with _db() as db:
        row = db.execute('SELECT * FROM charges WHERE id=?', (ident,)).fetchone()
    if not row or Decimal(row['amount']) != Decimal(str(valor)):
        raise ValueError('Cobrança local divergente.')
    raw = ident.removeprefix('nexget_')
    r = requests.get(BASE_URL + '/pix/qrcodes/' + quote(raw, safe=''), headers=_headers(), timeout=20)
    r.raise_for_status()
    body = r.json()
    d = body.get('transaction') or {}
    if body.get('status') != 'success' or str(d.get('id')) != raw:
        raise ValueError('Transação NexGet divergente.')
    if 'amount' in d and Decimal(str(d['amount'])) != Decimal(row['amount']):
        raise ValueError('Valor NexGet divergente.')
    status = d.get('status')
    if status not in ('pending', 'paid', 'failed', 'expired', 'refunded', 'processing'):
        raise ValueError('Status NexGet desconhecido.')
    return status


def enviar(message, valor, g):
    import database
    if not database.load_user_data(message.chat.id):
        return g['bot'].send_message(message.chat.id, 'Use /start antes de gerar o Pix.')
    if getattr(message.chat, 'type', 'private') != 'private':
        return g['bot'].send_message(message.chat.id, 'Gere o Pix na conversa privada com o bot.')
    try:
        _headers()
    except ValueError:
        return g['bot'].send_message(message.chat.id, 'O administrador precisa configurar as credenciais NexGet.')
    with _db() as db:
        payer = db.execute('SELECT uid FROM payers WHERE uid=?', (message.chat.id,)).fetchone()
    if not payer:
        if getattr(message.chat, 'type', 'private') != 'private':
            return g['bot'].send_message(message.chat.id, 'Gere o Pix na conversa privada com o bot.')
        prompt = g['bot'].send_message(message.chat.id, 'Para gerar o Pix, envie seus dados neste formato:\nNome completo | CPF ou CNPJ | email | telefone com DDD')
        def receber(m):
            if m.from_user.id != message.chat.id:
                return
            try:
                salvar_pagador(message.chat.id, m.text or '')
            except ValueError as e:
                return g['bot'].send_message(message.chat.id, str(e) + ' Use /pix para tentar novamente.')
            try:
                g['bot'].delete_message(m.chat.id, m.message_id)
            except Exception:
                pass
            enviar(message, valor, g)
        g['bot'].register_next_step_handler(prompt, receber)
        return
    try:
        r = criar(valor, message.chat.id)
    except Exception:
        return g['bot'].send_message(message.chat.id, 'Não foi possível gerar o Pix NexGet. Consulte o suporte antes de tentar outra cobrança.')
    from html import escape
    sent = g['bot'].send_photo(message.chat.id, io.BytesIO(r['qr_bytes']), caption=f"Pix de R$ {valor:.2f}\n\n<code>{escape(r['pix_copia_cola'])}</code>\n\nVerificação automática do pagamento.", parse_mode='HTML')
    atualizar(r['id_pag'], message_id=sent.message_id)
    import threading
    threading.Thread(target=g['verificar_pagamento'], args=(message.chat.id, r['id_pag'], valor, sent.message_id), daemon=True).start()


def retomar(g):
    import database
    import threading
    with _db() as db:
        rows = db.execute("SELECT * FROM charges WHERE status IN ('pending','processing','paid')").fetchall()
    for row in rows:
        user = database.load_user_data(row['uid']) or {}
        if any(str(p.get('id_pagamento')) == row['id'] for p in user.get('pagamentos', [])):
            continue
        threading.Thread(target=g['verificar_pagamento'], args=(row['uid'], row['id'], float(row['amount']), row['message_id']), daemon=True).start()
