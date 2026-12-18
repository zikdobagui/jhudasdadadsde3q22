# -*- coding: utf-8 -*-
"""
Sistema de cupons para compras no checkout.
- Usuário pode usar cupons como desconto
- Admin gera cupons
"""
import sqlite3
import threading
import time
import os
import json
import secrets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARQ = os.path.join(BASE_DIR, 'database', 'coupons.db')

_lock = threading.RLock()


def _con():
    """Abre conexão ao banco de cupons."""
    os.makedirs(os.path.dirname(os.path.abspath(ARQ)), exist_ok=True)
    c = sqlite3.connect(ARQ, timeout=15, check_same_thread=False)
    c.row_factory = sqlite3.Row
    with _lock:
        c.execute('''CREATE TABLE IF NOT EXISTS coupons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT UNIQUE NOT NULL,
            descricao TEXT,
            valor_desconto REAL NOT NULL,
            desconto_percentual INTEGER,
            valor_maximo REAL,
            usos_maximos INTEGER DEFAULT 1,
            usos_atuais INTEGER DEFAULT 0,
            user_id_original INTEGER,
            ativo INTEGER DEFAULT 1,
            criado_em INTEGER,
            vencimento INTEGER
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS coupon_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coupon_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            checkout_token TEXT,
            valor_desconto_aplicado REAL,
            usado_em INTEGER,
            FOREIGN KEY(coupon_id) REFERENCES coupons(id)
        )''')
        c.commit()
    return c


def validar_cupom(codigo, user_id):
    """
    Valida se o cupom é válido para o usuário.
    Retorna: {'valido': bool, 'desconto': float, 'mensagem': str}
    """
    codigo = str(codigo or '').strip().upper()
    if not codigo or len(codigo) > 100:
        return {'valido': False, 'desconto': 0, 'mensagem': 'Cupom inválido.'}

    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return {'valido': False, 'desconto': 0, 'mensagem': 'Usuário inválido.'}

    with _lock:
        c = _con()
        try:
            row = c.execute(
                "SELECT * FROM coupons WHERE codigo=?",
                (codigo,)
            ).fetchone()

            if row is None:
                return {'valido': False, 'desconto': 0, 'mensagem': 'Cupom não encontrado.'}

            if not row['ativo']:
                return {'valido': False, 'desconto': 0, 'mensagem': 'Este cupom não está ativo.'}

            if row['vencimento'] and row['vencimento'] < int(time.time()):
                return {'valido': False, 'desconto': 0, 'mensagem': 'Este cupom expirou.'}

            if row['usos_maximos'] and row['usos_atuais'] >= row['usos_maximos']:
                return {'valido': False, 'desconto': 0, 'mensagem': 'Este cupom atingiu o limite de usos.'}

            if row['user_id_original']:
                used = c.execute(
                    "SELECT COUNT(*) as cnt FROM coupon_usage WHERE coupon_id=? AND user_id=?",
                    (row['id'], user_id)
                ).fetchone()
                if used and used['cnt'] > 0:
                    return {'valido': False, 'desconto': 0, 'mensagem': 'Você já usou este cupom.'}

            return {
                'valido': True,
                'desconto': float(row['valor_desconto']),
                'desconto_percentual': row['desconto_percentual'],
                'valor_maximo': float(row['valor_maximo'] or 0),
                'mensagem': f"✓ Cupom válido! Desconto de R$ {float(row['valor_desconto']):.2f}"
            }
        finally:
            c.close()


def aplicar_cupom(codigo, user_id, valor_compra, checkout_token):
    """
    Aplica o cupom e retorna o valor do desconto.
    """
    validacao = validar_cupom(codigo, user_id)
    if not validacao['valido']:
        return None

    desconto = float(validacao['desconto'])

    if validacao.get('desconto_percentual'):
        desconto = round(valor_compra * desconto / 100.0, 2)
        valor_maximo = validacao.get('valor_maximo', 0)
        if valor_maximo > 0:
            desconto = min(desconto, valor_maximo)

    with _lock:
        c = _con()
        try:
            row = c.execute("SELECT id FROM coupons WHERE codigo=?", (str(codigo or '').strip().upper(),)).fetchone()
            if row:
                c.execute(
                    "INSERT INTO coupon_usage (coupon_id, user_id, checkout_token, valor_desconto_aplicado, usado_em) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (row['id'], int(user_id), checkout_token, desconto, int(time.time()))
                )
                c.execute(
                    "UPDATE coupons SET usos_atuais = usos_atuais + 1 WHERE id=?",
                    (row['id'],)
                )
                c.commit()
        finally:
            c.close()

    return desconto


def criar_cupom(codigo, valor_desconto, descricao='', desconto_percentual=False,
                valor_maximo=None, usos_maximos=1, user_id_original=None, dias_validade=30):
    """
    Cria um novo cupom.
    """
    codigo = str(codigo or '').strip().upper()
    if not codigo or len(codigo) > 100:
        raise ValueError('Código do cupom inválido.')

    with _lock:
        c = _con()
        try:
            vencimento = int(time.time()) + (dias_validade * 86400) if dias_validade else None
            c.execute(
                "INSERT INTO coupons (codigo, descricao, valor_desconto, desconto_percentual, "
                "valor_maximo, usos_maximos, user_id_original, criado_em, vencimento) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (codigo, descricao, float(valor_desconto), 1 if desconto_percentual else 0,
                 float(valor_maximo) if valor_maximo else None, usos_maximos,
                 int(user_id_original) if user_id_original else None, int(time.time()), vencimento)
            )
            c.commit()
            return {'ok': True, 'codigo': codigo}
        except sqlite3.IntegrityError:
            raise ValueError('Este código de cupom já existe.')
        finally:
            c.close()


def listar_cupons(user_id=None):
    """Lista cupons (do admin ou do usuário)."""
    with _lock:
        c = _con()
        try:
            if user_id:
                rows = c.execute(
                    "SELECT * FROM coupons WHERE user_id_original=? OR id IN "
                    "(SELECT coupon_id FROM coupon_usage WHERE user_id=?)",
                    (int(user_id), int(user_id))
                ).fetchall()
            else:
                rows = c.execute("SELECT * FROM coupons WHERE ativo=1").fetchall()
            return [dict(row) for row in rows]
        finally:
            c.close()
