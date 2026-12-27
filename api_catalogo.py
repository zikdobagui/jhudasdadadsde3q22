#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Servidor HTTP único que:
1. Serve o site do miniapp (HTML/CSS/JS/imagens) direto da pasta miniapp/
2. Serve o estoque em tempo real (/catalog.json) lendo direto do
   database/acessos.json local, sem gerar nada, sem GitHub, sem depender
   de nada externo.

Roda na porta 80 (obrigatório na SquareCloud) junto do bot.
NÃO expõe email/senha — só nome, preço, estoque e imagem.
"""

from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import parse_qs, quote, urlparse
from collections import defaultdict, deque
import hmac
import re
import json
import os
import sys
import traceback
import mimetypes
import tempfile
import threading
import time
import hashlib
import urllib.request

import database

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

MINIAPP_DIR = os.path.join(BASE_DIR, 'miniapp')
ACESSOS_FILE = os.path.join(BASE_DIR, 'database', 'acessos.json')
MINIAPP_IMAGES_FILE = os.path.join(BASE_DIR, 'database', 'miniapp_images.json')
CREDENTIALS_FILE = os.path.join(BASE_DIR, 'settings', 'credenciais.json')
stock_lock = threading.Lock()
rate_lock = threading.Lock()
request_log = defaultdict(deque)

MAX_BODY_BYTES = 16 * 1024
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 120
RATE_LIMIT_MAX_RESERVES = 30
MAX_FIELD_LENGTH = 200
MAX_SECRET_FIELD_LENGTH = 2000
SECURITY_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': "default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self' https://api.telegram.org https://t.me",
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
}


def _reseller_billing_enabled():
    return _load_credentials().get('reseller_billing_enabled', True) is not False


def _load_user_for_billing(user_id):
    user_data = database.load_user_data(user_id)
    if user_data is None:
        return None
    user_data['saldo'] = float(user_data.get('saldo', 0) or 0)
    return user_data


def _save_user_for_billing(user_id, user_data):
    database.save_user_data(user_id, user_data)


def _load_credentials():
    try:
        if os.path.exists(CREDENTIALS_FILE):
            with open(CREDENTIALS_FILE, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        traceback.print_exc()
    return {}


def _stock_api_key():
    return str(_load_credentials().get('stock_api_key', '')).strip()


def _same_secret(left, right):
    left = str(left or '').strip()
    right = str(right or '').strip()
    return bool(left) and hmac.compare_digest(left, right)


def _sha256(text):
    return hashlib.sha256(str(text or '').encode('utf-8')).hexdigest()


def _find_public_api_owner(received_key):
    received_key = str(received_key or '').strip()
    if not received_key:
        return None
    users_dir = os.path.join(BASE_DIR, 'database', 'users')
    if not os.path.isdir(users_dir):
        return None
    for filename in os.listdir(users_dir):
        if not filename.endswith('.json'):
            continue
        user_id = filename[:-5]
        try:
            user_data = database.load_user_data(user_id)
        except Exception:
            continue
        credencial = user_data.get('api_publica', {}) if isinstance(user_data, dict) else {}
        if not isinstance(credencial, dict) or credencial.get('active') is not True:
            continue
        stored_hash = str(credencial.get('key_hash', '')).strip()
        if stored_hash and _same_secret(stored_hash, _sha256(received_key)):
            return str(user_data.get('id', user_id))
        if _same_secret(credencial.get('key', ''), received_key):
            return str(user_data.get('id', user_id))
    return None


def _client_ip(handler):
    forwarded = handler.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',', 1)[0].strip()
    return handler.client_address[0] if handler.client_address else 'unknown'


def _rate_limited(identity, bucket='default', limit=RATE_LIMIT_MAX_REQUESTS):
    now = time.time()
    key = f'{bucket}:{identity}'
    with rate_lock:
        events = request_log[key]
        while events and now - events[0] > RATE_LIMIT_WINDOW_SECONDS:
            events.popleft()
        if len(events) >= limit:
            return True
        events.append(now)
    return False


def _clean_text(value, max_length=MAX_FIELD_LENGTH):
    text = str(value or '').strip()
    if len(text) > max_length:
        text = text[:max_length]
    return text.replace('\x00', '')


def _telegram_chat_profile(user_id):
    token = str(_load_credentials().get('api-bot', '')).strip()
    if not token:
        return {}
    try:
        url = f'https://api.telegram.org/bot{token}/getChat?chat_id={user_id}'
        with urllib.request.urlopen(url, timeout=8) as response:
            payload = json.loads(response.read().decode('utf-8'))
        return payload.get('result', {}) if payload.get('ok') else {}
    except Exception:
        return {}


def _public_user_profile(user_id):
    user_id = _clean_text(user_id, 32)
    if not user_id.isdigit():
        return None
    user_data = database.load_user_data(user_id)
    if not isinstance(user_data, dict):
        return {
            'id': user_id,
            'username': '',
            'saldo': 0,
        }
    first_name = _clean_text(user_data.get('first_name', ''), 64)
    last_name = _clean_text(user_data.get('last_name', ''), 64)
    username = _clean_text(user_data.get('username', ''), 64).lstrip('@')
    if username.lower() in ('usuario sem @', 'usuário sem @') or username.lower().startswith('user' + user_id):
        username = ''
    if not first_name or not username:
        telegram_profile = _telegram_chat_profile(user_id)
        first_name = first_name or _clean_text(telegram_profile.get('first_name', ''), 64)
        last_name = last_name or _clean_text(telegram_profile.get('last_name', ''), 64)
        username = username or _clean_text(telegram_profile.get('username', ''), 64).lstrip('@')
    return {
        'id': str(user_data.get('id', user_id)),
        'username': username,
        'first_name': first_name,
        'last_name': last_name,
        'avatar_url': f'/api/user/avatar?id={user_id}',
        'saldo': round(float(user_data.get('saldo', 0) or 0), 2),
    }


def _telegram_avatar(user_id):
    if not str(user_id).isdigit() or database.load_user_data(user_id) is None:
        return None
    token = str(_load_credentials().get('api-bot', '')).strip()
    if not token:
        return None
    try:
        photos_url = f'https://api.telegram.org/bot{token}/getUserProfilePhotos?user_id={user_id}&limit=1'
        with urllib.request.urlopen(photos_url, timeout=8) as response:
            photos = json.loads(response.read().decode('utf-8'))
        photo_sets = photos.get('result', {}).get('photos', [])
        if not photos.get('ok') or not photo_sets:
            return None
        file_id = photo_sets[0][-1]['file_id']
        with urllib.request.urlopen(f'https://api.telegram.org/bot{token}/getFile?file_id={quote(file_id)}', timeout=8) as response:
            file_info = json.loads(response.read().decode('utf-8'))
        file_path = file_info.get('result', {}).get('file_path')
        if not file_info.get('ok') or not file_path:
            return None
        with urllib.request.urlopen(f'https://api.telegram.org/file/bot{token}/{file_path}', timeout=10) as response:
            content_type = response.headers.get_content_type()
            if content_type == 'application/octet-stream':
                content_type = mimetypes.guess_type(file_path)[0] or 'image/jpeg'
            return response.read(), content_type
    except Exception:
        return None


# ─── API do bot de CÓDIGOS ────────────────────────────────────────────────────
# O bot de códigos (Ramon Codigos) depende destas rotas para saber quem comprou
# o quê. Se elas sumirem, ele recebe 404 e para de mostrar as contas dos clientes.
#   GET /api/user/<id>/exists   GET /api/user/<id>   GET /api/acessos   GET /api/produtos
CODIGOS_CAMPOS_PRIVADOS = ('api_publica',)
CODIGOS_PRODUTOS_TTL_SECONDS = 300
_codigos_produtos_cache = {'at': 0.0, 'produtos': []}
_codigos_produtos_lock = threading.Lock()


def _codigos_user_id(path):
    """/api/user/<id> ou /api/user/<id>/exists → (id, somente_exists). None se não for rota do bot de códigos."""
    partes = path.strip('/').split('/')
    if len(partes) not in (3, 4) or partes[:2] != ['api', 'user'] or not partes[2].isdigit():
        return None
    if len(partes) == 3:
        return partes[2], False
    if partes[3] == 'exists':
        return partes[2], True
    return None


def _codigos_produtos_vendidos():
    """Nomes únicos de serviço de todas as compras (lê todos os usuários; fica em cache)."""
    with _codigos_produtos_lock:
        if time.time() - _codigos_produtos_cache['at'] < CODIGOS_PRODUTOS_TTL_SECONDS:
            return list(_codigos_produtos_cache['produtos'])
        nomes = set()
        users_dir = os.path.join(BASE_DIR, 'database', 'users')
        if os.path.isdir(users_dir):
            for filename in os.listdir(users_dir):
                if not filename.endswith('.json'):
                    continue
                try:
                    user_data = database.load_user_data(filename[:-5])
                except Exception:
                    continue
                if not isinstance(user_data, dict):
                    continue
                for compra in user_data.get('compras', []) or []:
                    nome = str(compra.get('servico', '') if isinstance(compra, dict) else '').strip()
                    if nome:
                        nomes.add(nome)
        _codigos_produtos_cache['at'] = time.time()
        _codigos_produtos_cache['produtos'] = sorted(nomes)
        return list(_codigos_produtos_cache['produtos'])


def _public_error(reason):
    if reason == 'out_of_stock':
        return 404, {'error': reason}
    if reason == 'insufficient_reseller_balance':
        return 402, {'error': reason}
    return 400, {'error': reason}


def _save_acessos(data):
    os.makedirs(os.path.dirname(ACESSOS_FILE), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix='acessos-', suffix='.json', dir=os.path.dirname(ACESSOS_FILE))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
        os.replace(temp_path, ACESSOS_FILE)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _load_acessos():
    if not os.path.exists(ACESSOS_FILE):
        data = {'acessos': []}
        _save_acessos(data)
        return data

    with open(ACESSOS_FILE, 'r', encoding='utf-8') as f:
        raw = json.load(f)
    if isinstance(raw, list):
        return {'acessos': raw}
    if not isinstance(raw, dict):
        return {'acessos': []}
    raw.setdefault('acessos', [])
    return raw


def _load_images():
    try:
        if os.path.exists(MINIAPP_IMAGES_FILE):
            with open(MINIAPP_IMAGES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def gerar_catalogo():
    """Lê acessos.json AGORA (sempre atualizado) e retorna lista segura."""
    with open(ACESSOS_FILE, 'r', encoding='utf-8') as f:
        raw = json.load(f)

    acessos = raw.get('acessos', []) if isinstance(raw, dict) else raw
    image_map = _load_images()

    agrupados = {}
    for acesso in acessos:
        nome = (acesso.get('nome') or '').strip()
        if not nome:
            continue
        valor = float(acesso.get('valor', 0))
        if nome not in agrupados:
            agrupados[nome] = {
                'id': hashlib.sha1(nome.casefold().encode('utf-8')).hexdigest()[:16],
                'name': nome,
                'price': valor,
                'stock': 0,
                'descricao': acesso.get('descricao', ''),
                'duracao': acesso.get('duracao', '')
            }
        agrupados[nome]['stock'] += 1

    catalogo = []
    for produto in sorted(agrupados.values(), key=lambda x: x['name']):
        img = image_map.get(produto['name'])
        if img:
            produto['image'] = img
        catalogo.append(produto)

    return catalogo


def _descricoes_personalizadas():
    """Descrições editadas no bot principal (database/custom_descriptions.json), por nome do produto."""
    try:
        with open(os.path.join(BASE_DIR, 'database', 'custom_descriptions.json'), 'r', encoding='utf-8-sig') as f:
            dados = json.load(f).get('descriptions', {})
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def modelo_produto():
    """Modelo da tela do produto do bot principal, para as lojas filhas usarem igual.

    Sai sem a imagem de topo (link invisível com a logo da loja principal) e sem a linha
    'Prévia atual:' que às vezes fica salva por engano no texto."""
    try:
        with open(os.path.join(BASE_DIR, 'textos', 'exibir_servico.txt'), 'r', encoding='utf-8-sig') as f:
            texto = f.read()
    except OSError:
        return ''
    texto = re.sub(r'^\s*Pr[ée]via atual:\s*\n', '', texto, flags=re.IGNORECASE)
    texto = re.sub(r'<a\s+href=["\'][^"\']*["\']\s*>\s*(?:&#8203;|\u200b)?\s*</a>', '', texto, flags=re.IGNORECASE)
    return texto.strip()


def estoque_para_filhos(dono_id=''):
    """Resposta de /api/stock: produtos com a mesma descrição do bot principal e o modelo da tela.
    Com a chave de um dono, traz também o saldo que paga as vendas dele."""
    personalizadas = _descricoes_personalizadas()
    itens = []
    for item in gerar_catalogo():
        item = dict(item)
        if personalizadas.get(item['name']):
            item['descricao'] = personalizadas[item['name']]
        itens.append(item)
    resposta = {'stock': itens, 'modelo_produto': modelo_produto()}
    if dono_id and _reseller_billing_enabled():
        resposta['saldo'] = (_load_user_for_billing(dono_id) or {}).get('saldo', 0.0)
    return resposta


def _compra_api(acesso, valor, child_bot_id, buyer_id, sale_id):
    """Compra no formato do histórico do usuário (central.MudancaHistorico.add_compra)."""
    import pytz
    from datetime import datetime, timedelta
    agora = datetime.now(pytz.timezone('America/Sao_Paulo'))
    compra = {
        'servico': acesso.get('nome', ''), 'valor': valor,
        'email': acesso.get('email', ''), 'senha': acesso.get('senha', ''),
        'data': agora.strftime('%d/%m/%Y às %H:%M:%S'),
        'origem': 'api', 'child_bot_id': child_bot_id, 'buyer_id': buyer_id, 'sale_id': sale_id,
    }
    try:
        dias = int(acesso.get('duracao'))
        compra.update(duracao=dias, expira_em=(agora + timedelta(days=dias)).isoformat())
    except (TypeError, ValueError, OverflowError):
        pass   # produto sem prazo definido continua no histórico
    return compra


def reservar_primeiro_acesso(servico, child_bot_id='', buyer_id='', sale_id='', reseller_admin_id=''):
    servico = _clean_text(servico)
    child_bot_id = _clean_text(child_bot_id)
    buyer_id = _clean_text(buyer_id)
    sale_id = _clean_text(sale_id)
    reseller_admin_id = _clean_text(reseller_admin_id, 32)
    servico_key = servico.casefold()
    if not servico_key:
        return False, 'invalid_service', None

    with stock_lock:
        data = _load_acessos()
        acessos = data.get('acessos', [])

        for index, acesso in enumerate(acessos):
            if str(acesso.get('nome', '')).strip().casefold() == servico_key:
                valor = float(acesso.get('valor', 0) or 0)
                if _reseller_billing_enabled():
                    if not reseller_admin_id:
                        return False, 'missing_reseller_admin_id', None
                    reseller = _load_user_for_billing(reseller_admin_id)
                    if reseller is None:
                        return False, 'reseller_not_found', {'required_balance': valor}
                    if float(reseller.get('saldo', 0) or 0) < valor:
                        return False, 'insufficient_reseller_balance', {
                            'required_balance': valor,
                            'current_balance': float(reseller.get('saldo', 0) or 0)
                        }
                    reseller['saldo'] = round(float(reseller.get('saldo', 0) or 0) - valor, 2)
                    reseller.setdefault('compras', []).append(
                        _compra_api(acesso, valor, child_bot_id, buyer_id, sale_id))
                    reseller['total_compras'] = int(reseller.get('total_compras') or 0) + 1
                    _save_user_for_billing(reseller_admin_id, reseller)

                reservado = acessos.pop(index)
                _save_acessos(data)
                return True, 'reserved', {
                    'nome': reservado.get('nome', ''),
                    'valor': reservado.get('valor', 0),
                    'email': reservado.get('email', ''),
                    'senha': reservado.get('senha', ''),
                    'descricao': reservado.get('descricao', ''),
                    'duracao': reservado.get('duracao', ''),
                    'reserved_by': {
                        'child_bot_id': child_bot_id,
                        'buyer_id': buyer_id,
                        'sale_id': sale_id,
                        'reseller_admin_id': reseller_admin_id,
                    },
                    'billing': {
                        'charged': _reseller_billing_enabled(),
                        'reseller_admin_id': reseller_admin_id,
                        'amount': valor,
                    },
                }
    return False, 'out_of_stock', None


def notificar_venda_api(acesso, public_owner_id=''):
    """A reserva já está salva; falhas no Telegram não desfazem a compra."""
    import html
    import datetime
    import pytz
    import telebot
    import central as api
    from sale_notifications import enviar_venda_canal

    # threaded=False: sem isso cada venda deixava threads paradas para sempre no Bot Pai.
    bot = telebot.TeleBot(api.CredentialsChange.token_bot(), threaded=False)
    origem = acesso.get('reserved_by', {})
    user_id = public_owner_id or origem.get('reseller_admin_id') or origem.get('buyer_id') or 'Não informado'
    user = database.load_user_data(user_id) if str(user_id).isdigit() else None
    user = user or {}
    escape = lambda value: html.escape(str(value))
    username = str(user.get('username') or '').lstrip('@')
    comprador = f"@{username}" if username else user.get('first_name') or 'Sem username'
    horario = datetime.datetime.now(pytz.timezone('America/Sao_Paulo')).strftime('%d/%m/%Y %H:%M:%S')
    nome = acesso.get('nome', '')
    valor = acesso.get('valor', 0)
    texto = (
        '🛒 <b>NOVA COMPRA</b>\n\n'
        f'• <b>Cliente:</b> {escape(comprador)}\n'
        f'• <b>ID:</b> <code>{escape(user_id)}</code>\n'
        '• <b>Método:</b> API / Key\n'
        f'• <b>Tipo de key:</b> {"Pessoal do comprador" if public_owner_id else "Integração de estoque"}\n'
        f'• <b>Serviço:</b> {escape(nome)}\n'
        f'• <b>Valor:</b> R$ {float(valor):.2f}\n'
        f'• <b>Data:</b> {horario}\n'
        f'• <b>Email/Login:</b> <code>{escape(acesso.get("email", ""))}</code>\n'
        f'• <b>Senha:</b> <code>{escape(acesso.get("senha", ""))}</code>\n'
        f'• <b>Descrição:</b> {escape(acesso.get("descricao", ""))}'
    )
    if user:
        texto += f'\n• <b>Saldo após compra:</b> R$ {float(user.get("saldo", 0) or 0):.2f}'
    if origem.get('buyer_id') and str(origem['buyer_id']) != str(user_id):
        texto += f'\n• <b>Cliente na revenda:</b> <code>{escape(origem["buyer_id"])}</code>'
    try:
        bot.send_message(api.CredentialsChange.id_dono(), texto, parse_mode='HTML')
    except Exception:
        print('[VENDAS API] Falha ao enviar aviso ao administrador.', flush=True)
    try:
        enviar_venda_canal(bot, api.Notificacoes.id_grupo(), api.CredentialsChange.user_bot(),
                          user_id, nome, valor, horario)
    except Exception:
        print('[VENDAS API] Falha ao enviar aviso ao canal de referência.', flush=True)


def _notificar_venda_em_segundo_plano(acesso, public_owner_id=''):
    def executar():
        try:
            notificar_venda_api(acesso, public_owner_id)
        except Exception:
            print('[VENDAS API] Falha ao preparar notificações da compra.', flush=True)
    threading.Thread(target=executar, daemon=True, name='aviso-venda-api').start()


def adicionar_acesso(payload):
    if not isinstance(payload, dict):
        return False, 'Payload invalido'
    obrigatorios = ('nome', 'valor', 'email', 'senha')
    faltando = [campo for campo in obrigatorios if not str(payload.get(campo, '')).strip()]
    if faltando:
        return False, f"Campos obrigatórios faltando: {', '.join(faltando)}"

    item = {
        'nome': _clean_text(payload.get('nome', '')),
        'valor': payload.get('valor', 0),
        'descricao': _clean_text(payload.get('descricao', ''), MAX_SECRET_FIELD_LENGTH),
        'email': _clean_text(payload.get('email', ''), MAX_SECRET_FIELD_LENGTH),
        'senha': _clean_text(payload.get('senha', ''), MAX_SECRET_FIELD_LENGTH),
        'duracao': _clean_text(payload.get('duracao', '')),
    }

    with stock_lock:
        data = _load_acessos()
        data.setdefault('acessos', []).append(item)
        _save_acessos(data)

    return True, item


class Handler(SimpleHTTPRequestHandler):
    """Serve os arquivos estáticos do miniapp e o endpoint /catalog.json."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=MINIAPP_DIR, **kwargs)

    def do_GET(self):
        parsed_url = urlparse(self.path)
        path = parsed_url.path

        # Bot de códigos: com a chave certa não entra no limite por IP (ele faz
        # várias consultas por clique e todas saem do mesmo IP).
        if path in ('/api/acessos', '/api/produtos') or _codigos_user_id(path):
            if self._autorizado_codigos():
                self._responder_api_codigos(path)
                return
            if _rate_limited(_client_ip(self), 'get'):
                self._responder_json(429, {'error': 'rate_limited'})
                return
            self._responder_json(401, {'error': 'unauthorized'})
            return

        if _rate_limited(_client_ip(self), 'get'):
            self._responder_json(429, {'error': 'rate_limited'})
            return

        if path in ('/catalog', '/catalog.json'):
            self._responder_catalogo()
            return

        if path in ('/api/stock', '/api/stock/summary'):
            auth = self._autorizado()
            if not auth:
                self._responder_json(401, {'error': 'unauthorized'})
                return
            self._responder_json(200, estoque_para_filhos('' if auth == 'global' else auth))
            return

        if path == '/api/user':
            user_id = parse_qs(parsed_url.query).get('id', [''])[0]
            profile = _public_user_profile(user_id)
            if profile is None:
                self._responder_json(400, {'error': 'invalid_user'})
                return
            self._responder_json(200, profile)
            return

        if path == '/api/user/avatar':
            user_id = parse_qs(parsed_url.query).get('id', [''])[0]
            avatar = _telegram_avatar(user_id)
            if avatar is None:
                self.send_error(404, 'Avatar not found')
                return
            body, content_type = avatar
            self.send_response(200)
            self.send_header('Content-Type', content_type or 'image/jpeg')
            self.send_header('Cache-Control', 'private, max-age=300')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == '/health':
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Qualquer outra rota: serve arquivo estático da pasta miniapp/
        super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if _rate_limited(_client_ip(self), 'post'):
            self._responder_json(429, {'error': 'rate_limited'})
            return

        if path not in ('/api/stock/reserve', '/api/stock/add'):
            self._responder_json(404, {'error': 'not_found'})
            return

        auth = self._autorizado()
        if not auth:
            self._responder_json(401, {'error': 'unauthorized'})
            return

        payload = self._ler_json()
        if payload is None:
            self._responder_json(400, {'error': 'invalid_json'})
            return

        if path == '/api/stock/reserve':
            public_owner_id = auth if auth != 'global' else ''
            rate_identity = public_owner_id or _client_ip(self)
            if _rate_limited(rate_identity, 'reserve', RATE_LIMIT_MAX_RESERVES):
                self._responder_json(429, {'error': 'rate_limited'})
                return
            ok, reason, acesso = reservar_primeiro_acesso(
                payload.get('service'),
                payload.get('child_bot_id', ''),
                payload.get('buyer_id', ''),
                payload.get('sale_id', ''),
                public_owner_id or payload.get('reseller_admin_id', ''),
            )
            if not ok:
                status, payload = _public_error(reason)
                self._responder_json(status, payload)
                return
            # O login já saiu do estoque: responde primeiro. Esperar o Telegram aqui estourava
            # o tempo do bot filho, que perdia o login já reservado.
            try:
                self._responder_json(200, {'access': acesso})
            finally:
                _notificar_venda_em_segundo_plano(acesso, public_owner_id)
            return

        if auth != 'global':
            self._responder_json(403, {'error': 'admin_key_required'})
            return

        ok, resultado = adicionar_acesso(payload)
        if not ok:
            self._responder_json(400, {'error': resultado})
            return
        self._responder_json(201, {'access': resultado})

    def _autorizado(self):
        expected_key = _stock_api_key()
        received_key = self.headers.get('X-Stock-Key', '')
        if _same_secret(expected_key, received_key):
            return 'global'
        owner = _find_public_api_owner(received_key)
        if owner:
            return owner
        import botpai_servidor
        return botpai_servidor.dono_por_segredo(received_key)

    def _autorizado_codigos(self):
        # Só a chave global (stock_api_key): estas rotas devolvem logins e compras.
        received_key = self.headers.get('X-Stock-Key', '') or self.headers.get('X-API-Key', '')
        return _same_secret(_stock_api_key(), received_key)

    def _responder_api_codigos(self, path):
        try:
            if path == '/api/acessos':
                self._responder_json(200, {'ok': True, 'acessos': _load_acessos().get('acessos', [])})
                return
            if path == '/api/produtos':
                self._responder_json(200, {'ok': True, 'produtos': _codigos_produtos_vendidos()})
                return

            user_id, somente_exists = _codigos_user_id(path)
            user_data = database.load_user_data(user_id)
            existe = isinstance(user_data, dict)
            if somente_exists:
                self._responder_json(200, {'ok': True, 'exists': existe})
                return
            if not existe:
                self._responder_json(404, {'ok': False, 'error': 'Usuário não encontrado'})
                return
            user = {k: v for k, v in user_data.items() if k not in CODIGOS_CAMPOS_PRIVADOS}
            self._responder_json(200, {'ok': True, 'user': user})
        except Exception:
            traceback.print_exc()
            self._responder_json(500, {'ok': False, 'error': 'internal_error'})

    def _ler_json(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > MAX_BODY_BYTES:
                return None
            raw = self.rfile.read(length)
            return json.loads(raw.decode('utf-8') or '{}')
        except Exception:
            return None

    def _responder_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        self._send_security_headers()
        super().end_headers()

    def _send_security_headers(self):
        for header, value in SECURITY_HEADERS.items():
            self.send_header(header, value)

    def list_directory(self, path):
        self.send_error(403, 'Directory listing disabled')
        return None

    def _responder_catalogo(self):
        try:
            catalogo = gerar_catalogo()
            body = json.dumps(catalogo, ensure_ascii=False).encode('utf-8')

            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            traceback.print_exc()
            err = json.dumps({'error': 'Falha ao carregar estoque'}).encode('utf-8')
            self.send_response(503)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(err)))
            self.end_headers()
            self.wfile.write(err)

    def log_message(self, fmt, *args):
        # silencia logs HTTP repetitivos no console do bot
        pass


def iniciar(porta=80):
    server = ThreadingHTTPServer(('0.0.0.0', porta), Handler)
    print(f"[MINIAPP] Servidor rodando na porta {porta} — servindo site + estoque em tempo real")
    server.serve_forever()


if __name__ == '__main__':
    porta = int(os.getenv('PORT', '80'))
    iniciar(porta)
