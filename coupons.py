# -*- coding: utf-8 -*-
"""Cupons de desconto (valor fixo ou percentual) usados no carrinho do bot e no checkout."""
import os
import re
import sqlite3
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARQ = os.path.join(BASE_DIR, 'database', 'coupons.db')

_lock = threading.RLock()
_RE_CODIGO = re.compile(r'^[A-Z0-9_-]{3,40}$')
_iniciado = set()


def _con():
    os.makedirs(os.path.dirname(os.path.abspath(ARQ)), exist_ok=True)
    c = sqlite3.connect(ARQ, timeout=15, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    if ARQ not in _iniciado:
        with _lock:
            _migrar(c)
            _iniciado.add(ARQ)
    return c


def _migrar(c):
    c.execute('PRAGMA journal_mode=WAL')
    tabelas = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    antigos = []
    if 'coupons' in tabelas:
        colunas = {r[1] for r in c.execute('PRAGMA table_info(coupons)')}
        if 'percentual' not in colunas:
            antigos = [dict(r) for r in c.execute('SELECT * FROM coupons')]
            c.execute('DROP TABLE coupons')
    if 'coupon_usage' in tabelas:
        colunas = {r[1] for r in c.execute('PRAGMA table_info(coupon_usage)')}
        if 'referencia' not in colunas:
            c.execute('DROP TABLE coupon_usage')
    c.executescript('''
        CREATE TABLE IF NOT EXISTS coupons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT UNIQUE NOT NULL,
            descricao TEXT,
            valor REAL NOT NULL,
            percentual INTEGER NOT NULL DEFAULT 0,
            valor_maximo REAL,
            usos_maximos INTEGER,
            usos_por_cliente INTEGER,
            ativo INTEGER NOT NULL DEFAULT 1,
            criado_em INTEGER,
            vencimento INTEGER);
        CREATE TABLE IF NOT EXISTS coupon_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coupon_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            referencia TEXT UNIQUE NOT NULL,
            valor_compra REAL,
            desconto REAL,
            usado_em INTEGER);
        CREATE INDEX IF NOT EXISTS ix_usage_cupom ON coupon_usage(coupon_id, user_id);
    ''')
    for a in antigos:
        c.execute('INSERT OR IGNORE INTO coupons (codigo, descricao, valor, percentual, valor_maximo, usos_maximos, '
                  'usos_por_cliente, ativo, criado_em, vencimento) VALUES (?,?,?,?,?,?,?,?,?,?)',
                  (a.get('codigo'), a.get('descricao'), float(a.get('valor_desconto') or 0),
                   1 if a.get('desconto_percentual') else 0, a.get('valor_maximo'), a.get('usos_maximos'), 1,
                   1 if a.get('ativo', 1) else 0, a.get('criado_em'), a.get('vencimento')))


def _normalizar(codigo):
    return str(codigo or '').strip().upper()


def _desconto(row, valor_compra):
    if valor_compra is None:
        return 0.0
    valor_compra = max(0.0, float(valor_compra))
    if row['percentual']:
        d = valor_compra * float(row['valor']) / 100.0
        if row['valor_maximo']:
            d = min(d, float(row['valor_maximo']))
    else:
        d = float(row['valor'])
    return round(min(d, valor_compra), 2)


def _checar(c, codigo, user_id):
    """Devolve (row, None) se o cupom pode ser usado por user_id, senão (row|None, mensagem)."""
    if not _RE_CODIGO.match(codigo):
        return None, 'Cupom inválido.'
    row = c.execute('SELECT * FROM coupons WHERE codigo=?', (codigo,)).fetchone()
    if row is None:
        return None, 'Cupom não encontrado.'
    if not row['ativo']:
        return row, 'Este cupom não está mais ativo.'
    if row['vencimento'] and row['vencimento'] < int(time.time()):
        return row, 'Este cupom expirou.'
    if row['usos_maximos'] is not None:
        total = c.execute('SELECT COUNT(*) FROM coupon_usage WHERE coupon_id=?', (row['id'],)).fetchone()[0]
        if total >= row['usos_maximos']:
            return row, 'Este cupom esgotou.'
    if row['usos_por_cliente'] is not None:
        meus = c.execute('SELECT COUNT(*) FROM coupon_usage WHERE coupon_id=? AND user_id=?',
                         (row['id'], int(user_id))).fetchone()[0]
        if meus >= row['usos_por_cliente']:
            return row, 'Você já usou este cupom.'
    return row, None


def criar_cupom(codigo, valor, descricao='', percentual=False, valor_maximo=None, usos_maximos=None,
                usos_por_cliente=1, dias_validade=30):
    codigo = _normalizar(codigo)
    if not _RE_CODIGO.match(codigo):
        raise ValueError('Código inválido: use de 3 a 40 letras, números, _ ou -.')
    try:
        valor = float(str(valor).replace(',', '.'))
    except (TypeError, ValueError):
        raise ValueError('Valor do desconto inválido.')
    if valor != valor or valor <= 0:
        raise ValueError('O desconto precisa ser maior que zero.')
    if percentual and valor > 100:
        raise ValueError('Desconto percentual vai de 0 a 100%.')
    if valor_maximo is not None:
        valor_maximo = float(valor_maximo)
        if valor_maximo <= 0:
            valor_maximo = None
    for nome, v in (('Usos máximos', usos_maximos), ('Usos por cliente', usos_por_cliente)):
        if v is not None and int(v) < 1:
            raise ValueError(f'{nome} precisa ser pelo menos 1.')
    agora = int(time.time())
    vencimento = agora + int(dias_validade) * 86400 if dias_validade else None
    with _lock:
        c = _con()
        try:
            c.execute('INSERT INTO coupons (codigo, descricao, valor, percentual, valor_maximo, usos_maximos, '
                      'usos_por_cliente, ativo, criado_em, vencimento) VALUES (?,?,?,?,?,?,?,1,?,?)',
                      (codigo, str(descricao or '')[:300], valor, 1 if percentual else 0, valor_maximo,
                       int(usos_maximos) if usos_maximos is not None else None,
                       int(usos_por_cliente) if usos_por_cliente is not None else None, agora, vencimento))
            return dict(c.execute('SELECT * FROM coupons WHERE codigo=?', (codigo,)).fetchone())
        except sqlite3.IntegrityError:
            raise ValueError('Já existe um cupom com esse código.')
        finally:
            c.close()


def validar_cupom(codigo, user_id, valor_compra=None):
    codigo = _normalizar(codigo)
    with _lock:
        c = _con()
        try:
            row, erro = _checar(c, codigo, user_id)
        finally:
            c.close()
    if erro:
        return {'valido': False, 'mensagem': erro, 'codigo': codigo, 'desconto': 0.0,
                'percentual': bool(row and row['percentual']), 'valor': float(row['valor']) if row else 0.0}
    desconto = _desconto(row, valor_compra)
    return {'valido': True, 'mensagem': 'Cupom válido!', 'codigo': codigo, 'desconto': desconto,
            'percentual': bool(row['percentual']), 'valor': float(row['valor'])}


def resgatar_cupom(codigo, user_id, valor_compra, referencia):
    codigo = _normalizar(codigo)
    referencia = str(referencia or '').strip()
    if not referencia:
        raise ValueError('Referência do resgate ausente.')
    with _lock:
        c = _con()
        try:
            c.execute('BEGIN IMMEDIATE')
            try:
                row, erro = _checar(c, codigo, user_id)
                if erro:
                    raise ValueError(erro)
                desconto = _desconto(row, valor_compra)
                c.execute('INSERT INTO coupon_usage (coupon_id, user_id, referencia, valor_compra, desconto, usado_em) '
                          'VALUES (?,?,?,?,?,?)', (row['id'], int(user_id), referencia, float(valor_compra),
                                                   desconto, int(time.time())))
                c.execute('COMMIT')
                return desconto
            except sqlite3.IntegrityError:
                c.execute('ROLLBACK')
                raise ValueError('Este resgate já foi registrado.')
            except Exception:
                c.execute('ROLLBACK')
                raise
        finally:
            c.close()


def estornar_cupom(referencia):
    with _lock:
        c = _con()
        try:
            return c.execute('DELETE FROM coupon_usage WHERE referencia=?', (str(referencia or ''),)).rowcount > 0
        finally:
            c.close()


def listar_cupons(incluir_inativos=False):
    with _lock:
        c = _con()
        try:
            sql = ('SELECT c.*, (SELECT COUNT(*) FROM coupon_usage u WHERE u.coupon_id=c.id) AS usos, '
                   '(SELECT COALESCE(SUM(desconto),0) FROM coupon_usage u WHERE u.coupon_id=c.id) AS total_desconto '
                   'FROM coupons c')
            if not incluir_inativos:
                sql += ' WHERE c.ativo=1'
            return [dict(r) for r in c.execute(sql + ' ORDER BY c.id DESC')]
        finally:
            c.close()


def desativar_cupom(codigo):
    with _lock:
        c = _con()
        try:
            return c.execute('UPDATE coupons SET ativo=0 WHERE codigo=? AND ativo=1',
                             (_normalizar(codigo),)).rowcount > 0
        finally:
            c.close()
