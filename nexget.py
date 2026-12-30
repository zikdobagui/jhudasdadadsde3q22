"""NexGet: cobranças exclusivamente Pix e consulta autenticada de status."""
import io
import json
import re
import random
import traceback
from pathlib import Path
import sqlite3
import uuid
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import quote
import requests
from utils import pagador_configurado

BASE_URL = 'https://api.nexget.com.br/api/v1'
DB_PATH = 'database/nexget.db'
PESSOAS_PATH = 'pessoas.json'
PAGADOR_EXEMPLO = dict(
    debtor_name='Cliente Exemplo',
    debtor_document_number='71422400409',
    email='cliente@example.com',
    phone='11900000000',
)
PAGADOR_INSTRUCOES = 'Envie Nome completo | CPF ou CNPJ | email | telefone com DDD'


class PagadorAusente(ValueError):
    """Sem nome e CPF de pagador: a cobrança nem chega a ser enviada à NexGet."""


def _ocultar(texto, privados=()):
    texto = str(texto)
    for valor in sorted((str(v) for v in privados if v), key=len, reverse=True):
        texto = texto.replace(valor, '[oculto]')
    texto = re.sub(r'[\w.+-]+@[\w.-]+', '[email oculto]', texto)
    texto = re.sub(r'(?<!\d)\d{10,}(?!\d)', '[documento/telefone oculto]', texto)
    return texto[:2500].replace('\n', ' ')


def _log(texto, privados=()):
    print('[NEXGET] ' + _ocultar(texto, privados), flush=True)


def _resumo_resposta(response, privados):
    try:
        body = response.json()
    except ValueError:
        return 'Resposta não JSON (conteúdo omitido).'
    if not isinstance(body, dict):
        return 'Formato JSON inesperado.'
    # Somente campos de diagnóstico; nunca imprimir transação, QR ou payload completo.
    campos = {k: body[k] for k in ('status', 'reason', 'message', 'error', 'errors', 'code', 'detail') if k in body}
    texto = json.dumps(campos, ensure_ascii=False, default=str)
    for valor in sorted((str(v) for v in privados if v), key=len, reverse=True):
        texto = texto.replace(valor, '[oculto]')
    return texto


def config():
    with open('settings/credenciais.json', encoding='utf-8-sig') as f:
        return json.load(f).get('gateway_pagamento', {}).get('nexget', {})


def _headers():
    c = config()
    token = str(c.get('authorization') or '').strip()
    secret = str(c.get('api_secret') or '').strip()
    if token.lower().startswith('bearer '):
        token = token[7:].strip()
    if not token or not secret:
        raise ValueError('Configure Authorization e X-API-Secret da NexGet.')
    return {'Authorization': 'Bearer ' + token, 'X-API-Secret': secret, 'Accept': 'application/json'}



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
    partes = [x.strip() for x in (texto.split('|') if '|' in texto else texto.splitlines()) if x.strip()]
    if len(partes) != 4:
        raise ValueError(PAGADOR_INSTRUCOES)
    nome, documento, email, telefone = partes
    documento = re.sub(r'\D', '', documento)
    telefone = re.sub(r'\D', '', telefone)
    if len(nome) < 3 or len(documento) not in (11, 14) or '@' not in email or not 10 <= len(telefone) <= 13:
        raise ValueError('Confira nome, documento, email e telefone.\n\n' + PAGADOR_INSTRUCOES)
    data = dict(debtor_name=nome, debtor_document_number=documento, email=email, phone=telefone)
    with _db() as db:
        db.execute('INSERT OR REPLACE INTO payers VALUES (?,?)', (int(uid), json.dumps(data)))


def _pagador_pessoas():
    fixo = pagador_configurado()
    if fixo:
        return dict(debtor_name=fixo[1], debtor_document_number=fixo[0])
    try:
        with open(PESSOAS_PATH, encoding='utf-8-sig') as arquivo:
            data = json.load(arquivo)
    except (OSError, ValueError):
        _log('Não foi possível ler pessoas.json.')
        data = {}
    pessoas = data.get('pessoa', []) if isinstance(data, dict) else []
    validas = []
    for pessoa in pessoas if isinstance(pessoas, list) else []:
        if not isinstance(pessoa, dict):
            continue
        nome = str(pessoa.get('nome') or '').strip()
        cpf = re.sub(r'\D', '', str(pessoa.get('cpf') or ''))
        if len(nome) >= 3 and len(cpf) == 11:
            validas.append(dict(debtor_name=nome, debtor_document_number=cpf))
    if not validas:
        raise PagadorAusente('Defina o pagador com /pagador Nome Completo CPF para gerar o Pix NexGet.')
    return random.choice(validas)


def criar(valor, uid):
    try:
        return _criar(valor, uid)
    except Exception as exc:
        # Frames sem mensagem da exceção: erros de rede podem incluir dados sensíveis.
        frames = ' > '.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in traceback.extract_tb(exc.__traceback__))
        detalhe = str(exc) if isinstance(exc, (ValueError, sqlite3.Error)) and not isinstance(exc, requests.RequestException) else 'Consulte a etapa e o HTTP registrados acima.'
        _log(f'Falha ao criar Pix: {type(exc).__name__}; {detalhe}; origem={frames}', PAGADOR_EXEMPLO.values())
        raise


def _criar(valor, uid):
    amount = Decimal(str(valor))
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('.01')):
        raise ValueError('Valor Pix inválido.')
    headers = _headers()
    payload = PAGADOR_EXEMPLO.copy()
    payload.update(_pagador_pessoas())
    payload.update(amount=float(amount), method_pay='pix')
    headers['Idempotency-Key'] = str(uuid.uuid4())
    # Sem repetição automática de POST: uma resposta perdida pode representar cobrança criada.
    privados = list(headers.values()) + [headers['Authorization'][7:]] + list(payload.values())
    _log(f'Criando Pix: POST /pix/qrcodes; valor={amount}; referência={headers["Idempotency-Key"]}')
    r = requests.post(BASE_URL + '/pix/qrcodes', headers=headers, json=payload, timeout=30)
    diagnostico = _ocultar(f'HTTP {r.status_code}; diagnóstico=' + _resumo_resposta(r, privados), privados)
    _log('Criação: ' + diagnostico)
    try:
        r.raise_for_status()
    except requests.HTTPError as exc:
        exc.diagnostico = diagnostico
        raise
    body = r.json()
    d = body.get('transaction') or {}
    copia = d.get('qrcode') or d.get('qr_code')
    if body.get('status') != 'success' or not d.get('id') or not isinstance(copia, str) or not copia:
        raise ValueError('Resposta NexGet sem os dados da cobrança.')
    if Decimal(str(d.get('amount'))) != amount:
        raise ValueError('Valor retornado pela NexGet divergente.')
    ident = 'nexget_' + str(d['id'])
    _log('Resposta validada; salvando cobrança no banco local.')
    with _db() as db:
        db.execute('INSERT INTO charges(id,uid,amount,copia) VALUES(?,?,?,?)', (ident, int(uid), str(amount), copia))
    _log('Cobrança salva; gerando imagem QR.')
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
    try:
        r = criar(valor, message.chat.id)
    except Exception as exc:
        if isinstance(exc, PagadorAusente):
            motivo = 'falta o pagador.\nDefina com: /pagador Nome Completo 12345678909'
        else:
            motivo = getattr(exc, 'diagnostico', type(exc).__name__)[:1000]
        try:
            # Sem parse_mode: o texto vem da NexGet e já sai sem credenciais nem dados do pagador.
            g['bot'].send_message(g['api'].CredentialsChange.id_dono(), '🚨 Pix NexGet não gerado: ' + motivo, parse_mode='')
        except Exception as erro:
            _log(f'Aviso ao dono falhou: {type(erro).__name__}')
        return g['bot'].send_message(message.chat.id, 'Não foi possível gerar o Pix NexGet. Consulte o suporte antes de tentar outra cobrança.')
    from html import escape
    import pix_checkout
    fallback = f"Pix de R$ {valor:.2f}\n\n<code>{escape(r['pix_copia_cola'])}</code>\n\nVerificação automática do pagamento."
    try:
        aguardando = g['api'].Botoes.aguardando_pagamento()
    except Exception:
        aguardando = None
    # Uma mensagem: QR de Ano-Novo + botão "Abrir tela de pagamento" (Mini App) quando há site https.
    sent, _ = pix_checkout.enviar(g['bot'], message.chat.id, valor, r['id_pag'], r['pix_copia_cola'],
                                  legenda_fallback=fallback, qr_bytes=r['qr_bytes'], gateway='nexget',
                                  texto_aguardando=aguardando)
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
