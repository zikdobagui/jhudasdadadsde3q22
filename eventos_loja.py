# -*- coding: utf-8 -*-
"""Eventos da loja: Ano-Novo (pedido de presente), Caixa Surpresa e SAC.

O evento de Ano-Novo entrou no lugar do de Natal. As chaves internas continuam natal_* de propósito:
o banco, as permissões da equipe e os bots filhos ainda sem atualização dependem desses nomes.

1. Ano-Novo: o admin liga o evento e anuncia; o cliente conta o que quer ganhar e o admin aprova
   (podendo mandar um prêmio) ou recusa pelo painel. O cliente é avisado nos dois casos.
2. Caixa surpresa: o admin monta a lista de prêmios (tipo, valor, peso/chance, estoque) e manda
   caixas para todos, para N clientes sorteados ou para 1 cliente. Cada caixa abre uma única vez e
   sorteia um prêmio (pelo peso, só prêmios ativos com estoque).
3. SAC: sugestões e reclamações com número de protocolo; o admin responde ou arquiva pelo painel.

Tipos de prêmio: saldo, gift (gift card), cupom (texto livre), desconto (% de cashback na próxima
compra, com teto) e produto (uma unidade por linha; cada entrega consome uma linha).

Tudo fica em database/eventos_loja.db (SQLite). Funciona igual no bot principal e nos bots filhos.
O painel usa só estado() e acao(); o bot chama configurar() e instalar_handlers().
"""
import html
import json
import os
import re
import secrets
import sqlite3
import string
import threading
import time
import random

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ARQ = os.path.join(BASE_DIR, 'database', 'eventos_loja.db')
USERS_DIR = os.path.join(BASE_DIR, 'database', 'users')
ADMINS_JSON = os.path.join(BASE_DIR, 'database', 'admins.json')

INTERVALO_ENVIO = 0.05          # ~20 mensagens/s nos envios em massa
SAC_MAX_24H = 5
LIM_TEXTO_ADMIN = 1500
LIM_DESEJO = 300
LIM_SAC = 1000
LIM_MENSAGEM = 2000
LIM_TITULO = 60
LIM_TEMPO_SAC = 60
TIPOS = ('saldo', 'gift', 'cupom', 'desconto', 'produto')
TIPOS_SAC = {'ticket': '🎫 Ticket', 'sugestao': '💡 Sugestão', 'reclamacao': '⚠️ Reclamação'}

TEXTO_NATAL_PADRAO = (
    '🎆 <b>O Ano-Novo chegou na loja!</b> 🥂\n\n'
    'Conte pra gente o que você gostaria de ganhar para começar 2027 com o pé direito. '
    'Os pedidos serão analisados e alguns clientes vão ganhar presentes de verdade! 🎁\n\n'
    'Toque no botão abaixo e faça o seu pedido.'
)
TEXTO_CAIXA_PADRAO = (
    '🎁 <b>Você ganhou uma Caixa Surpresa!</b>\n\n'
    'Dentro dela tem um prêmio esperando por você. ✨\n'
    'Toque no botão abaixo para abrir.'
)
CONFIG_PADRAO = {
    'natal_ativo': False,
    'natal_texto': TEXTO_NATAL_PADRAO,
    'natal_botao_menu': True,
    'caixa_texto': TEXTO_CAIXA_PADRAO,
    'sac_ativo': True,
    # Tempo de resposta mostrado ao cliente em cada opção do SAC (editável no painel; vazio = não mostra).
    'sac_tempo_direto': 'conforme a disponibilidade do atendente',
    'sac_tempo_ticket': 'por ordem de chegada',
}

_lock = threading.RLock()
_ctx = {'bot': None, 'api': None, 'admins_fn': None, 'clientes_fn': None, 'loja_fn': None}
_iniciado_em = None
_rng = random.SystemRandom()
_progresso = {'anuncio': None, 'envio': None}
_threads = {'anuncio': None, 'envio': None}


class ErroEvento(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg = msg
        self.status = status


def _log(texto):
    print(f'[EVENTOS] {texto}', flush=True)


# ------------------------------------------------------------------ banco
def _con():
    global _iniciado_em
    os.makedirs(os.path.dirname(os.path.abspath(ARQ)), exist_ok=True)
    c = sqlite3.connect(ARQ, timeout=15, check_same_thread=False)
    c.row_factory = sqlite3.Row
    if _iniciado_em != ARQ:
        with _lock:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''
                CREATE TABLE IF NOT EXISTS config (chave TEXT PRIMARY KEY, valor TEXT);
                CREATE TABLE IF NOT EXISTS pedidos (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
                    nome TEXT, username TEXT, desejo TEXT, status TEXT, resposta TEXT, premio TEXT,
                    criado_em INTEGER, atualizado_em INTEGER);
                CREATE INDEX IF NOT EXISTS ix_pedidos_user ON pedidos(user_id, status);
                CREATE TABLE IF NOT EXISTS premios (id INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT, titulo TEXT,
                    valor REAL, valor_max REAL, texto TEXT, peso INTEGER, estoque INTEGER, ativo INTEGER,
                    entregues INTEGER DEFAULT 0, criado_em INTEGER);
                CREATE TABLE IF NOT EXISTS caixas (id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE,
                    user_id INTEGER, nome TEXT, status TEXT, premio_id INTEGER, premio_titulo TEXT,
                    criado_em INTEGER, aberto_em INTEGER);
                CREATE TABLE IF NOT EXISTS descontos (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
                    pct REAL, valor_max REAL, origem TEXT, status TEXT, criado_em INTEGER, usado_em INTEGER,
                    compra_valor REAL, credito REAL);
                CREATE INDEX IF NOT EXISTS ix_descontos_user ON descontos(user_id, status);
                CREATE TABLE IF NOT EXISTS sac (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, nome TEXT,
                    username TEXT, tipo TEXT, texto TEXT, status TEXT, resposta TEXT, criado_em INTEGER,
                    respondido_em INTEGER);
                CREATE INDEX IF NOT EXISTS ix_sac_user ON sac(user_id, criado_em);
            ''')
            c.commit()
            _iniciado_em = ARQ
    return c


def _agora():
    return int(time.time())


def _kv_get(c, chave, padrao=None):
    row = c.execute('SELECT valor FROM config WHERE chave=?', (chave,)).fetchone()
    if not row:
        return padrao
    try:
        return json.loads(row['valor'])
    except Exception:
        return padrao


def _kv_set(c, chave, valor):
    c.execute('INSERT OR REPLACE INTO config (chave, valor) VALUES (?, ?)', (chave, json.dumps(valor, ensure_ascii=False)))


# ------------------------------------------------------------------ utilidades
def _bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v or '').strip().lower() in ('1', 'true', 'sim', 'on', 'yes', 's')


def _num(v, campo, minimo, maximo, inteiro=False):
    try:
        if isinstance(v, bool):
            raise ValueError
        n = float(str(v).replace(',', '.')) if isinstance(v, str) else float(v)
        if n != n:
            raise ValueError
    except (TypeError, ValueError):
        raise ErroEvento(f'{campo} inválido.')
    if inteiro:
        if n != int(n):
            raise ErroEvento(f'{campo} deve ser um número inteiro.')
        n = int(n)
    if n < minimo or n > maximo:
        raise ErroEvento(f'{campo} deve estar entre {minimo} e {maximo}.')
    return round(n, 2) if not inteiro else n


def _id(dados, campo='id'):
    return _num((dados or {}).get(campo), campo, 1, 10 ** 15, inteiro=True)


def _brl(v):
    return 'R$ ' + f'{float(v):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')


def _pct(v):
    v = float(v)
    return f'{int(v)}%' if v == int(v) else f'{v:.2f}'.rstrip('0').rstrip('.').replace('.', ',') + '%'


_TAGS_OK = ('b', 'i', 'u', 's', 'code', 'blockquote')


def sanitizar_html(texto):
    """Escapa tudo e devolve só as tags permitidas (b, i, u, s, code, a href, blockquote)."""
    t = html.escape(str(texto or ''), quote=True)
    t = re.sub(r'&lt;(/?)(b|i|u|s|code|blockquote)&gt;', r'<\1\2>', t, flags=re.I)
    t = re.sub(r'&lt;(/?)(strong|em)&gt;', lambda m: f'<{m.group(1)}{"b" if m.group(2).lower() == "strong" else "i"}>', t, flags=re.I)
    t = re.sub(r'&lt;a href=(?:&quot;|&#x27;)((?:https?|tg)://[^\s<>]*?)(?:&quot;|&#x27;)&gt;', r'<a href="\1">', t, flags=re.I)
    t = re.sub(r'&lt;/a&gt;', '</a>', t, flags=re.I)
    return t


def _html_balanceado(t):
    pilha = []
    for m in re.finditer(r'<(/?)([a-z]+)[^>]*>', t):
        fecha, tag = m.group(1), m.group(2).lower()
        if not fecha:
            pilha.append(tag)
        elif not pilha or pilha.pop() != tag:
            return False
    return not pilha


def _texto_admin(v, campo, limite, obrigatorio=True):
    t = str(v if v is not None else '').strip()
    if not t:
        if obrigatorio:
            raise ErroEvento(f'{campo} não pode ficar vazio.')
        return ''
    if len(t) > limite:
        raise ErroEvento(f'{campo} pode ter no máximo {limite} caracteres.')
    t = sanitizar_html(t)
    if not _html_balanceado(t):
        raise ErroEvento(f'{campo}: há tags HTML abertas sem fechar (ou fechadas na ordem errada).')
    return t


def _nome_de(user):
    nome = ' '.join(p for p in (getattr(user, 'first_name', '') or '', getattr(user, 'last_name', '') or '') if p).strip()
    return nome[:80], str(getattr(user, 'username', '') or '').lstrip('@')[:64]


def _dados_usuario(uid):
    try:
        with open(os.path.join(USERS_DIR, f'{int(uid)}.json'), 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _nome_usuario(uid):
    d = _dados_usuario(uid)
    nome = ' '.join(p for p in (d.get('first_name') or '', d.get('last_name') or '') if p).strip()
    if not nome:
        un = str(d.get('username') or '')
        nome = '' if un.startswith('User') else un
    return nome[:80]


# ------------------------------------------------------------------ configuração
def _admins_padrao():
    ids = set()
    api = _ctx.get('api')
    try:
        ids.add(int(api.CredentialsChange.id_dono()))
    except Exception:
        pass
    try:
        with open(ADMINS_JSON, 'r', encoding='utf-8') as f:
            for a in json.load(f).get('admins', []):
                try:
                    ids.add(int(a.get('id')))
                except Exception:
                    pass
    except Exception:
        pass
    return sorted(ids)


def _clientes_padrao():
    ids = []
    try:
        nomes = os.listdir(USERS_DIR)
    except Exception:
        return ids
    for nome in nomes:
        if not nome.endswith('.json'):
            continue
        try:
            uid = int(nome[:-5])
        except ValueError:
            continue
        d = _dados_usuario(uid)
        if str(d.get('banned', 'False')) == 'True':
            continue
        ids.append(uid)
    return ids


def configurar(bot, api, admins_fn=None, clientes_fn=None, loja_fn=None):
    """Chamado uma vez pelo bot.py. Também envolve add_compra para aplicar os descontos (cashback)."""
    _ctx.update(bot=bot, api=api, admins_fn=admins_fn, clientes_fn=clientes_fn, loja_fn=loja_fn)
    _envolver_add_compra(api)
    try:
        with _lock:
            c = _con()
            c.close()
        _virar_ano_novo()
    except Exception as erro:
        _log(f'Falha ao abrir o banco: {erro}')


def _virar_ano_novo():
    """Roda uma única vez por bot: encerra o Natal e abre o Ano-Novo.
    No bot principal o evento já fica ligado; no bot filho vale o que o dono do filho tinha escolhido."""
    with _lock:
        c = _con()
        try:
            if _kv_get(c, 'ano_novo_desde'):
                return
            salvo = _kv_get(c, 'config', {}) or {}
            if 'natal_texto' in salvo:
                _kv_set(c, 'natal_texto_2026', salvo.pop('natal_texto'))   # guardado, fora de uso
            if os.getenv('BOTPAI_FILHO') != '1':
                salvo['natal_ativo'] = True
            _kv_set(c, 'config', salvo)
            _kv_set(c, 'ano_novo_desde', _agora())
            c.commit()
        finally:
            c.close()


def _desde(c):
    """Pedidos anteriores a este momento são do Natal."""
    return int(_kv_get(c, 'ano_novo_desde', 0) or 0)


def _admins():
    try:
        fn = _ctx.get('admins_fn')
        return [int(x) for x in (fn() if fn else _admins_padrao())]
    except Exception as erro:
        _log(f'Falha ao listar admins: {erro}')
        return []


def _clientes():
    fn = _ctx.get('clientes_fn')
    ids = fn() if fn else _clientes_padrao()
    vistos, saida = set(), []
    for x in ids or []:
        try:
            x = int(x)
        except (TypeError, ValueError):
            continue
        if x not in vistos:
            vistos.add(x)
            saida.append(x)
    return saida


def config():
    with _lock:
        c = _con()
        try:
            salvo = _kv_get(c, 'config', {}) or {}
        finally:
            c.close()
    cfg = dict(CONFIG_PADRAO)
    for k in cfg:
        if k in salvo:
            cfg[k] = salvo[k]
    for k in ('natal_ativo', 'natal_botao_menu', 'sac_ativo'):
        cfg[k] = bool(cfg[k])
    return cfg


def natal_ativo():
    return config()['natal_ativo']


def mostrar_botao_natal():
    cfg = config()
    return cfg['natal_ativo'] and cfg['natal_botao_menu']


def sac_ativo():
    return config()['sac_ativo']


# ------------------------------------------------------------------ envio pelo bot
def link_suporte_direto():
    """Link do suporte da loja (Telegram/WhatsApp), ou '' se não houver um link que abra em botão."""
    try:
        link = str(_ctx['api'].CredentialsChange.SuporteInfo.link_suporte() or '').strip()
    except Exception:
        return ''
    if re.match(r'(www\.)?(t\.me|wa\.me|telegram\.me)/', link, re.I):
        link = 'https://' + link
    return link if re.match(r'(https?|tg)://\S+$', link, re.I) else ''


def _markup(linhas):
    from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup
    m = InlineKeyboardMarkup()
    for linha in linhas:
        m.row(*[InlineKeyboardButton(t, url=d) if '://' in d else InlineKeyboardButton(t, callback_data=d)
                for t, d in linha])
    return m


def _enviar(uid, texto, botoes=None):
    bot = _ctx.get('bot')
    if bot is None:
        raise ErroEvento('Bot não configurado.', 503)
    kwargs = {'parse_mode': 'HTML', 'disable_web_page_preview': True}
    if botoes:
        kwargs['reply_markup'] = _markup(botoes)
    for tentativa in range(2):
        try:
            return bot.send_message(int(uid), texto, **kwargs)
        except Exception as erro:
            espera = getattr(erro, 'result_json', None) or {}
            retry = (espera.get('parameters') or {}).get('retry_after') if isinstance(espera, dict) else None
            if tentativa == 0 and retry:
                time.sleep(min(float(retry), 30))
                continue
            raise


def _tentar_enviar(uid, texto, botoes=None):
    try:
        _enviar(uid, texto, botoes)
        return True
    except Exception as erro:
        _log(f'Não foi possível enviar mensagem ao usuário {uid}: {str(erro)[:120]}')
        return False


def _avisar_admins(texto):
    for aid in _admins():
        _tentar_enviar(aid, texto)


def _cliente_label(nome, username, uid):
    partes = [html.escape(nome or 'Cliente')]
    if username:
        partes.append('@' + html.escape(username))
    partes.append(f'<code>{int(uid)}</code>')
    return ' '.join(partes)


# ------------------------------------------------------------------ prêmios
def _titulo_padrao(tipo, valor=None, valor_max=None, titulo=None):
    if tipo == 'saldo':
        return f'{_brl(valor)} de saldo'
    if tipo == 'gift':
        return f'Gift card de {_brl(valor)}'
    if tipo == 'desconto':
        return f'{_pct(valor)} de desconto'
    if tipo == 'cupom':
        return 'Cupom'
    return 'Produto'


def _linhas(texto):
    return [l.strip() for l in str(texto or '').replace('\r', '').split('\n') if l.strip()]


def _validar_premio(dados, existente=None, inline=False):
    """Valida os campos de um prêmio e devolve o dict normalizado (sem id)."""
    d = dados or {}
    tipo = str(d.get('tipo') or (existente or {}).get('tipo') or '').strip().lower()
    if tipo not in TIPOS:
        raise ErroEvento('Tipo de prêmio inválido (use saldo, gift, cupom, desconto ou produto).')
    p = {'tipo': tipo, 'valor': None, 'valor_max': None, 'texto': None}
    if tipo in ('saldo', 'gift'):
        p['valor'] = _num(d.get('valor'), 'Valor', 0.01, 1000)
    elif tipo == 'desconto':
        p['valor'] = _num(d.get('valor'), 'Porcentagem de desconto', 1, 90)
        vm = d.get('valor_max')
        p['valor_max'] = 50.0 if vm in (None, '') else _num(vm, 'Valor máximo do desconto', 0.01, 1000)
    elif tipo == 'cupom':
        t = str(d.get('texto') or '').strip()
        if not t:
            raise ErroEvento('Informe o código ou as instruções do cupom.')
        if len(t) > 1000:
            raise ErroEvento('O texto do cupom pode ter no máximo 1000 caracteres.')
        p['texto'] = t
    elif tipo == 'produto':
        if 'texto' in d and d.get('texto') is not None:
            linhas = _linhas(d.get('texto'))
            if not linhas:
                raise ErroEvento('Informe ao menos uma unidade do produto (uma por linha).')
            if any(len(l) > 1000 for l in linhas):
                raise ErroEvento('Cada unidade do produto pode ter no máximo 1000 caracteres.')
            p['texto'] = '\n'.join(linhas)
        elif existente is not None and existente.get('tipo') == 'produto':
            p['texto'] = existente.get('texto') or ''
        else:
            raise ErroEvento('Informe ao menos uma unidade do produto (uma por linha).')
    titulo = str(d.get('titulo') or '').strip()
    if tipo == 'produto' and not titulo:
        raise ErroEvento('Informe o nome do produto.')
    if len(titulo) > LIM_TITULO:
        raise ErroEvento(f'O título pode ter no máximo {LIM_TITULO} caracteres.')
    p['titulo'] = titulo or _titulo_padrao(tipo, p['valor'], p['valor_max'])
    if inline:
        return p
    peso = d.get('peso')
    p['peso'] = 10 if peso in (None, '') else _num(peso, 'Peso', 1, 1000, inteiro=True)
    est = d.get('estoque')
    if tipo == 'produto' or est in (None, ''):
        p['estoque'] = None
    else:
        p['estoque'] = _num(est, 'Estoque', 0, 10 ** 9, inteiro=True)
    p['ativo'] = True if d.get('ativo') is None else _bool(d.get('ativo'))
    return p


def _estoque_de(row):
    if row['tipo'] == 'produto':
        return len(_linhas(row['texto']))
    return row['estoque']


def _disponivel(row):
    if not row['ativo']:
        return False
    est = _estoque_de(row)
    return est is None or est > 0


def _premio_publico(row, total_peso=None):
    p = {
        'id': row['id'], 'tipo': row['tipo'], 'titulo': row['titulo'],
        'valor': row['valor'], 'valor_max': row['valor_max'],
        'peso': row['peso'], 'estoque': _estoque_de(row), 'ativo': bool(row['ativo']),
        'entregues': row['entregues'] or 0, 'chance_pct': 0.0,
    }
    if row['tipo'] == 'cupom':
        p['texto'] = row['texto']   # o código do cupom é do próprio admin; produto NUNCA expõe as linhas
    if total_peso and _disponivel(row):
        p['chance_pct'] = round(row['peso'] * 100.0 / total_peso, 1)
    return p


def _sortear(c):
    """Sorteia (pelo peso) e reserva um prêmio. Devolve dict do prêmio com 'unidade' (produto) ou None."""
    rows = [r for r in c.execute('SELECT * FROM premios WHERE ativo=1 ORDER BY id').fetchall() if _disponivel(r)]
    if not rows:
        return None
    total = sum(max(1, int(r['peso'] or 1)) for r in rows)
    alvo = _rng.randrange(total)
    escolhido = rows[-1]
    for r in rows:
        alvo -= max(1, int(r['peso'] or 1))
        if alvo < 0:
            escolhido = r
            break
    p = dict(escolhido)
    if p['tipo'] == 'produto':
        linhas = _linhas(p['texto'])
        p['unidade'] = linhas[0]
        c.execute('UPDATE premios SET texto=?, entregues=entregues+1 WHERE id=?', ('\n'.join(linhas[1:]), p['id']))
    elif p['estoque'] is not None:
        cur = c.execute('UPDATE premios SET estoque=estoque-1, entregues=entregues+1 WHERE id=? AND estoque>0', (p['id'],))
        if cur.rowcount != 1:
            return None
    else:
        c.execute('UPDATE premios SET entregues=entregues+1 WHERE id=?', (p['id'],))
    return p


def _codigo_gift():
    alfabeto = string.ascii_uppercase + string.digits
    return ''.join(secrets.choice(alfabeto) for _ in range(10))


def _entregar(c, uid, p, origem):
    """Entrega o prêmio ao usuário. Devolve (texto_html_para_o_cliente, resumo_curto)."""
    api = _ctx.get('api')
    tipo, titulo = p['tipo'], html.escape(p.get('titulo') or '')
    if tipo in ('saldo', 'gift') and api is None:
        raise ErroEvento('API da loja não configurada.', 503)
    if tipo == 'saldo':
        verificar = getattr(getattr(api, 'InfoUser', None), 'verificar_usuario', None)
        if verificar is not None and not verificar(uid):
            raise ErroEvento('Este cliente não está cadastrado no bot (precisa dar /start).')
        api.InfoUser.add_saldo(uid, float(p['valor']))
        return (f'💰 <b>{_brl(p["valor"])}</b> de saldo foram adicionados à sua conta!',
                f'Saldo {_brl(p["valor"])}')
    if tipo == 'gift':
        codigo = _codigo_gift()
        api.GiftCard.create_gift(codigo, float(p['valor']))
        return (f'🎟️ <b>Gift card de {_brl(p["valor"])}</b>\n\nSeu código: <code>{codigo}</code>\n'
                f'Para usar, envie: <code>/resgatar {codigo}</code>',
                f'Gift card {_brl(p["valor"])}')
    if tipo == 'cupom':
        return (f'🏷️ <b>{titulo}</b>\n\n{html.escape(p.get("texto") or "")}', f'Cupom: {p.get("titulo")}')
    if tipo == 'desconto':
        cap = float(p.get('valor_max') or 50)
        c.execute('INSERT INTO descontos (user_id, pct, valor_max, origem, status, criado_em) VALUES (?,?,?,?,?,?)',
                  (int(uid), float(p['valor']), cap, origem, 'pendente', _agora()))
        return (f'🏷️ Você ganhou <b>{_pct(p["valor"])} de desconto</b> na sua próxima compra (até {_brl(cap)})!\n'
                f'O valor do desconto volta para você como saldo logo depois da compra.',
                f'Desconto {_pct(p["valor"])} (até {_brl(cap)})')
    if tipo == 'produto':
        unidade = p.get('unidade') if p.get('unidade') is not None else (p.get('texto') or '')
        return (f'📦 <b>{titulo}</b>\n\n<code>{html.escape(unidade)}</code>', f'Produto: {p.get("titulo")}')
    raise ErroEvento('Tipo de prêmio inválido.')


# ------------------------------------------------------------------ desconto (cashback)
def aplicar_desconto(user_id, valor_compra):
    """Aplica o desconto pendente mais antigo do usuário sobre esta compra (vira saldo). Devolve o crédito."""
    try:
        valor = float(valor_compra)
        uid = int(user_id)
    except (TypeError, ValueError):
        return 0.0
    if valor <= 0:
        return 0.0
    api = _ctx.get('api')
    with _lock:
        c = _con()
        try:
            row = c.execute("SELECT * FROM descontos WHERE user_id=? AND status='pendente' ORDER BY id LIMIT 1",
                            (uid,)).fetchone()
            if row is None:
                return 0.0
            credito = round(min(valor * float(row['pct']) / 100.0, float(row['valor_max'] or 50)), 2)
            if credito <= 0:
                return 0.0
            cur = c.execute("UPDATE descontos SET status='usado', usado_em=?, compra_valor=?, credito=? "
                            "WHERE id=? AND status='pendente'", (_agora(), valor, credito, row['id']))
            if cur.rowcount != 1:
                return 0.0
            api.InfoUser.add_saldo(uid, credito)
            c.commit()
        except Exception as erro:
            c.rollback()
            _log(f'Falha ao aplicar desconto: {erro}')
            return 0.0
        finally:
            c.close()
    _tentar_enviar(uid, f'🏷️ <b>Desconto aplicado!</b>\n\nSeu desconto de {_pct(row["pct"])} na compra de '
                        f'{_brl(valor)} voltou para você: <b>{_brl(credito)}</b> foram adicionados ao seu saldo. 💰')
    return credito


def _envolver_add_compra(api):
    for nome_cls in ('MudancaHistorico', 'InfoUser'):
        cls = getattr(api, nome_cls, None)
        original = getattr(cls, 'add_compra', None) if cls is not None else None
        if original is None or getattr(original, '_eventos_loja', False):
            continue

        def add_compra(*args, _original=original, **kwargs):
            resultado = _original(*args, **kwargs)
            try:
                uid = args[0] if args else kwargs.get('id')
                valor = args[2] if len(args) > 2 else kwargs.get('valor')
                aplicar_desconto(uid, valor)
            except Exception as erro:
                _log(f'Falha no cashback de desconto: {erro}')
            return resultado

        add_compra._eventos_loja = True
        add_compra._original = original
        try:
            setattr(cls, 'add_compra', add_compra)
        except Exception as erro:
            _log(f'Não foi possível envolver {nome_cls}.add_compra: {erro}')


# ------------------------------------------------------------------ Ano-Novo (cliente)
def pedido_pendente(user_id):
    with _lock:
        c = _con()
        try:
            row = c.execute("SELECT * FROM pedidos WHERE user_id=? AND status='pendente' AND criado_em>=? "
                            'ORDER BY id DESC LIMIT 1', (int(user_id), _desde(c))).fetchone()
            return dict(row) if row else None
        finally:
            c.close()


def registrar_pedido(user, desejo):
    """Cria (ou edita, se já houver um pendente) o pedido de Ano-Novo do cliente. Devolve (id, editado)."""
    if not natal_ativo():
        raise ErroEvento('O evento de Ano-Novo não está ativo no momento.')
    desejo = str(desejo or '').strip()
    if not desejo:
        raise ErroEvento('Escreva o que você gostaria de ganhar.')
    if len(desejo) > LIM_DESEJO:
        raise ErroEvento(f'Seu pedido pode ter no máximo {LIM_DESEJO} caracteres (o seu tem {len(desejo)}).')
    uid = int(user.id)
    nome, username = _nome_de(user)
    agora = _agora()
    with _lock:
        c = _con()
        try:
            row = c.execute("SELECT id FROM pedidos WHERE user_id=? AND status='pendente' AND criado_em>=? "
                            'ORDER BY id DESC LIMIT 1', (uid, _desde(c))).fetchone()
            if row:
                c.execute('UPDATE pedidos SET desejo=?, nome=?, username=?, atualizado_em=? WHERE id=?',
                          (desejo, nome, username, agora, row['id']))
                pid, editado = row['id'], True
            else:
                cur = c.execute('INSERT INTO pedidos (user_id, nome, username, desejo, status, criado_em, atualizado_em) '
                                "VALUES (?,?,?,?,'pendente',?,?)", (uid, nome, username, desejo, agora, agora))
                pid, editado = cur.lastrowid, False
            c.commit()
        finally:
            c.close()
    _avisar_admins(f'🎆 <b>{"PEDIDO DE ANO-NOVO EDITADO" if editado else "NOVO PEDIDO DE ANO-NOVO"}</b>\n\n'
                   f'Cliente: {_cliente_label(nome, username, uid)}\n'
                   f'Pedido: {html.escape(desejo)}\n\n<i>Aprove ou recuse pelo painel (aba 🎆 Ano-Novo).</i>')
    return pid, editado


# ------------------------------------------------------------------ Caixa (cliente)
def abrir_caixa(user_id, token):
    """Abre a caixa (uma única vez). Devolve (ok, texto_html)."""
    token = str(token or '')[:64]
    uid = int(user_id)
    with _lock:
        c = _con()
        try:
            row = c.execute('SELECT * FROM caixas WHERE token=?', (token,)).fetchone()
            if row is None:
                return False, 'Caixa não encontrada.'
            if int(row['user_id']) != uid:
                return False, 'Esta caixa não é sua. 🙂'
            cur = c.execute("UPDATE caixas SET status='aberta', aberto_em=? WHERE id=? AND status='enviada'",
                            (_agora(), row['id']))
            if cur.rowcount != 1:
                return False, 'Esta caixa já foi aberta.'
            p = _sortear(c)
            if p is None:
                c.rollback()
                return False, '😕 No momento não há prêmios disponíveis. Sua caixa continua guardada, tente abrir mais tarde!'
            try:
                texto, resumo = _entregar(c, uid, p, f'caixa:{row["id"]}')
            except Exception as erro:
                _log(f'Falha ao entregar prêmio da caixa {row["id"]}: {erro}')
                c.rollback()
                return False, 'Não foi possível abrir sua caixa agora. Tente novamente em instantes.'
            c.execute('UPDATE caixas SET premio_id=?, premio_titulo=? WHERE id=?', (p['id'], resumo, row['id']))
            c.commit()
        finally:
            c.close()
    return True, texto


# ------------------------------------------------------------------ SAC (cliente)
def sac_restante(user_id):
    with _lock:
        c = _con()
        try:
            n = c.execute('SELECT COUNT(*) FROM sac WHERE user_id=? AND criado_em>?',
                          (int(user_id), _agora() - 86400)).fetchone()[0]
        finally:
            c.close()
    return max(0, SAC_MAX_24H - n)


def protocolo(sid):
    return f'#{int(sid):06d}'


def registrar_sac(user, tipo, texto):
    """Registra um ticket, sugestão ou reclamação. Devolve o protocolo (ex.: '#000012')."""
    if not sac_ativo():
        raise ErroEvento('O SAC não está disponível no momento.')
    if tipo not in TIPOS_SAC:
        raise ErroEvento('Tipo inválido.')
    texto = str(texto or '').strip()
    if not texto:
        raise ErroEvento('Escreva sua mensagem.')
    if len(texto) > LIM_SAC:
        raise ErroEvento(f'Sua mensagem pode ter no máximo {LIM_SAC} caracteres (a sua tem {len(texto)}).')
    uid = int(user.id)
    nome, username = _nome_de(user)
    with _lock:
        if sac_restante(uid) <= 0:
            raise ErroEvento(f'Você já enviou {SAC_MAX_24H} mensagens nas últimas 24 horas. Tente novamente mais tarde.', 429)
        c = _con()
        try:
            cur = c.execute("INSERT INTO sac (user_id, nome, username, tipo, texto, status, criado_em) "
                            "VALUES (?,?,?,?,?,'aberto',?)", (uid, nome, username, tipo, texto, _agora()))
            sid = cur.lastrowid
            c.commit()
        finally:
            c.close()
    _avisar_admins(f'💬 <b>NOVO SAC — {TIPOS_SAC[tipo]}</b>\n\nProtocolo: <b>{protocolo(sid)}</b>\n'
                   f'Cliente: {_cliente_label(nome, username, uid)}\n\n{html.escape(texto)}\n\n'
                   f'<i>Responda pelo painel (aba 💬 SAC).</i>')
    return protocolo(sid)


# ------------------------------------------------------------------ envios em massa
def _prog_vazio():
    return {'rodando': False, 'total': 0, 'ok': 0, 'falha': 0, 'em': 0}


def _prog(chave):
    mem = _progresso.get(chave)
    if mem is not None:
        return dict(mem)
    with _lock:
        c = _con()
        try:
            salvo = _kv_get(c, 'prog_' + chave)
        finally:
            c.close()
    p = _prog_vazio()
    if isinstance(salvo, dict):
        p.update({k: salvo.get(k, p[k]) for k in p})
    p['rodando'] = False
    return p


def _salvar_prog(chave):
    try:
        with _lock:
            c = _con()
            try:
                _kv_set(c, 'prog_' + chave, _progresso[chave])
                c.commit()
            finally:
                c.close()
    except Exception as erro:
        _log(f'Falha ao salvar progresso: {erro}')


def _iniciar_envio(chave, ids, enviar_um):
    with _lock:
        t = _threads.get(chave)
        if (t is not None and t.is_alive()) or (_progresso.get(chave) or {}).get('rodando'):
            raise ErroEvento('Já existe um envio em andamento. Aguarde terminar.', 409)
        _progresso[chave] = {'rodando': True, 'total': len(ids), 'ok': 0, 'falha': 0, 'em': _agora()}

    def rodar():
        prog = _progresso[chave]
        try:
            for n, uid in enumerate(ids, 1):
                try:
                    ok = enviar_um(uid)
                except Exception as erro:
                    _log(f'Falha no envio ({chave}) para {uid}: {str(erro)[:120]}')
                    ok = False
                prog['ok' if ok else 'falha'] += 1
                if n % 100 == 0:
                    _salvar_prog(chave)
                if INTERVALO_ENVIO:
                    time.sleep(INTERVALO_ENVIO)
        finally:
            prog['rodando'] = False
            _salvar_prog(chave)
            _log(f'Envio {chave} concluído: {prog["ok"]} ok, {prog["falha"]} falha(s) de {prog["total"]}.')

    _salvar_prog(chave)
    t = threading.Thread(target=rodar, name=f'eventos_{chave}', daemon=True)
    _threads[chave] = t
    t.start()
    return len(ids)


def _enviar_caixa(uid, texto):
    token = secrets.token_urlsafe(12)
    with _lock:
        c = _con()
        try:
            cur = c.execute("INSERT INTO caixas (token, user_id, nome, status, criado_em) VALUES (?,?,?,'enviada',?)",
                            (token, int(uid), _nome_usuario(uid), _agora()))
            cid = cur.lastrowid
            c.commit()
        finally:
            c.close()
    if _tentar_enviar(uid, texto, [[('🎁 ABRIR CAIXA', f'ev_caixa:{token}')]]):
        return True
    with _lock:
        c = _con()
        try:
            c.execute("DELETE FROM caixas WHERE id=? AND status='enviada'", (cid,))
            c.commit()
        finally:
            c.close()
    return False


# ------------------------------------------------------------------ painel
def estado(limite=200):
    try:
        limite = max(1, min(int(limite), 2000))
    except (TypeError, ValueError):
        limite = 200
    cfg = config()
    with _lock:
        c = _con()
        try:
            pedidos = [dict(r) for r in c.execute(
                "SELECT id, user_id, nome, username, desejo, status, resposta, premio, criado_em, atualizado_em "
                "FROM pedidos ORDER BY (status='pendente') DESC, id DESC LIMIT ?", (limite,))]
            cont_p = {'pendente': 0, 'aprovado': 0, 'recusado': 0}
            for r in c.execute('SELECT status, COUNT(*) n FROM pedidos GROUP BY status'):
                if r['status'] in cont_p:
                    cont_p[r['status']] = r['n']
            rows = c.execute('SELECT * FROM premios ORDER BY id').fetchall()
            total_peso = sum(int(r['peso'] or 0) for r in rows if _disponivel(r))
            premios = [_premio_publico(r, total_peso) for r in rows]
            enviadas = c.execute('SELECT COUNT(*) FROM caixas').fetchone()[0]
            abertas = c.execute("SELECT COUNT(*) FROM caixas WHERE status='aberta'").fetchone()[0]
            ultimas = [dict(r) for r in c.execute(
                'SELECT id, user_id, nome, status, premio_titulo, criado_em, aberto_em FROM caixas ORDER BY id DESC LIMIT 50')]
            itens = [dict(r) for r in c.execute(
                "SELECT id, user_id, nome, username, tipo, texto, status, resposta, criado_em, respondido_em "
                "FROM sac ORDER BY (status='aberto') DESC, id DESC LIMIT ?", (limite,))]
            cont_s = {'aberto': 0, 'respondido': 0, 'arquivado': 0}
            for r in c.execute('SELECT status, COUNT(*) n FROM sac GROUP BY status'):
                if r['status'] in cont_s:
                    cont_s[r['status']] = r['n']
        finally:
            c.close()
    return {
        'config': cfg,
        'natal': {'pedidos': pedidos, 'contagem': cont_p, 'anuncio': _prog('anuncio')},
        'caixa': {'premios': premios, 'enviadas': enviadas, 'abertas': abertas, 'ultimas': ultimas,
                  'envio': _prog('envio')},
        'sac': {'itens': itens, 'contagem': cont_s},
    }


def _acao_config(d):
    with _lock:
        c = _con()
        try:
            salvo = _kv_get(c, 'config', {}) or {}
            for k in ('natal_ativo', 'natal_botao_menu', 'sac_ativo'):
                if k in d and d[k] is not None:
                    salvo[k] = _bool(d[k])
            for k in ('natal_texto', 'caixa_texto'):
                if k in d and d[k] is not None:
                    salvo[k] = _texto_admin(d[k], 'O texto', LIM_TEXTO_ADMIN)
            for k in ('sac_tempo_direto', 'sac_tempo_ticket'):
                if k in d and d[k] is not None:
                    tempo = ' '.join(str(d[k]).split())
                    if len(tempo) > LIM_TEMPO_SAC:
                        raise ErroEvento(f'O tempo de resposta pode ter no máximo {LIM_TEMPO_SAC} caracteres.')
                    salvo[k] = tempo
            _kv_set(c, 'config', salvo)
            c.commit()
        finally:
            c.close()
    return {'config': config()}


def _acao_natal_anunciar(d):
    cfg = config()
    if not cfg['natal_ativo']:
        raise ErroEvento('Ative o evento de Ano-Novo antes de anunciar.')
    texto = _texto_admin(d.get('texto'), 'O texto do anúncio', LIM_TEXTO_ADMIN, obrigatorio=False) or cfg['natal_texto']
    if _ctx.get('bot') is None:
        raise ErroEvento('Bot não configurado.', 503)
    botoes = [[('🎁 Pedir meu presente', 'ev_natal_pedir')]]
    total = _iniciar_envio('anuncio', _clientes(), lambda uid: _tentar_enviar(uid, texto, botoes))
    return {'total': total}


def _acao_natal_responder(d):
    pid = _id(d)
    decisao = str(d.get('decisao') or '').strip().lower()
    if decisao not in ('aprovar', 'recusar'):
        raise ErroEvento('Decisão inválida (use aprovar ou recusar).')
    mensagem = _texto_admin(d.get('mensagem'), 'A mensagem', LIM_MENSAGEM, obrigatorio=False)
    premio = d.get('premio') or None
    if decisao == 'recusar':
        premio = None
    if premio is not None:
        if not isinstance(premio, dict):
            raise ErroEvento('Prêmio inválido.')
        premio = _validar_premio(premio, inline=True)
    entregue = None
    with _lock:
        c = _con()
        try:
            row = c.execute('SELECT * FROM pedidos WHERE id=?', (pid,)).fetchone()
            if row is None:
                raise ErroEvento('Pedido não encontrado.', 404)
            do_natal = int(row['criado_em'] or 0) < _desde(c)
            novo = 'aprovado' if decisao == 'aprovar' else 'recusado'
            cur = c.execute("UPDATE pedidos SET status=?, resposta=?, atualizado_em=? WHERE id=? AND status='pendente'",
                            (novo, mensagem or None, _agora(), pid))
            if cur.rowcount != 1:
                raise ErroEvento('Este pedido já foi respondido.', 409)
            texto_premio = ''
            if premio is not None:
                try:
                    texto_premio, entregue = _entregar(c, row['user_id'], premio, f'natal:{pid}')
                except ErroEvento:
                    c.rollback()
                    raise
                except Exception as erro:
                    c.rollback()
                    _log(f'Falha ao entregar prêmio do pedido {pid}: {erro}')
                    raise ErroEvento('Não foi possível entregar o prêmio. Tente novamente.', 500)
                c.execute('UPDATE pedidos SET premio=? WHERE id=?', (entregue, pid))
            c.commit()
        finally:
            c.close()
    uid = row['user_id']
    festa = 'Natal' if do_natal else 'Ano-Novo'
    if decisao == 'aprovar':
        texto = f'🎆 <b>Seu pedido de {festa} foi aprovado!</b> 🥂\n\n'
        if mensagem:
            texto += mensagem + '\n\n'
        if texto_premio:
            texto += '🎁 <b>Seu presente:</b>\n' + texto_premio
        else:
            texto += 'Obrigado por participar! 🎁'
    else:
        texto = f'🎆 <b>Sobre o seu pedido de {festa}</b>\n\nInfelizmente não foi possível atender o seu pedido desta vez.'
        if mensagem:
            texto += '\n\n' + mensagem
        texto += '\n\nObrigado por participar e feliz Ano-Novo! 🥂'
    _tentar_enviar(uid, texto)
    return {'ok': True, 'entregue': entregue}


def _acao_natal_remover(d):
    pid = _id(d)
    with _lock:
        c = _con()
        try:
            if c.execute('DELETE FROM pedidos WHERE id=?', (pid,)).rowcount != 1:
                raise ErroEvento('Pedido não encontrado.', 404)
            c.commit()
        finally:
            c.close()
    return {'ok': True}


def _acao_premio_salvar(d):
    with _lock:
        c = _con()
        try:
            existente = None
            if d.get('id') not in (None, '', 0):
                pid = _id(d)
                row = c.execute('SELECT * FROM premios WHERE id=?', (pid,)).fetchone()
                if row is None:
                    raise ErroEvento('Prêmio não encontrado.', 404)
                existente = dict(row)
            p = _validar_premio(d, existente)
            campos = (p['tipo'], p['titulo'], p['valor'], p['valor_max'], p['texto'], p['peso'], p['estoque'],
                      1 if p['ativo'] else 0)
            if existente:
                c.execute('UPDATE premios SET tipo=?, titulo=?, valor=?, valor_max=?, texto=?, peso=?, estoque=?, ativo=? '
                          'WHERE id=?', campos + (existente['id'],))
                pid = existente['id']
            else:
                pid = c.execute('INSERT INTO premios (tipo, titulo, valor, valor_max, texto, peso, estoque, ativo, '
                                'entregues, criado_em) VALUES (?,?,?,?,?,?,?,?,0,?)', campos + (_agora(),)).lastrowid
            c.commit()
            rows = c.execute('SELECT * FROM premios').fetchall()
            total_peso = sum(int(r['peso'] or 0) for r in rows if _disponivel(r))
            row = next(r for r in rows if r['id'] == pid)
            return {'premio': _premio_publico(row, total_peso)}
        finally:
            c.close()


def _acao_premio_remover(d):
    pid = _id(d)
    with _lock:
        c = _con()
        try:
            if c.execute('DELETE FROM premios WHERE id=?', (pid,)).rowcount != 1:
                raise ErroEvento('Prêmio não encontrado.', 404)
            c.commit()
        finally:
            c.close()
    return {'ok': True}


def _acao_caixa_enviar(d):
    alvo = str(d.get('alvo') or '').strip().lower()
    if alvo not in ('todos', 'aleatorio', 'cliente'):
        raise ErroEvento('Escolha para quem enviar: todos, aleatorio ou cliente.')
    texto = _texto_admin(d.get('texto'), 'O texto da caixa', LIM_TEXTO_ADMIN, obrigatorio=False) or config()['caixa_texto']
    with _lock:
        c = _con()
        try:
            disponiveis = [r for r in c.execute('SELECT * FROM premios WHERE ativo=1').fetchall() if _disponivel(r)]
        finally:
            c.close()
    if not disponiveis:
        raise ErroEvento('Cadastre ao menos um prêmio ativo e com estoque antes de enviar caixas.')
    if _ctx.get('bot') is None:
        raise ErroEvento('Bot não configurado.', 503)
    if alvo == 'cliente':
        ids = [_num(d.get('user_id'), 'ID do cliente', 1, 10 ** 15, inteiro=True)]
    else:
        ids = _clientes()
        if alvo == 'aleatorio':
            qtd = _num(d.get('quantidade'), 'Quantidade', 1, 5000, inteiro=True)
            ids = _rng.sample(ids, min(qtd, len(ids)))
    total = _iniciar_envio('envio', ids, lambda uid: _enviar_caixa(uid, texto))
    return {'total': total}


def _acao_sac_responder(d):
    sid = _id(d)
    mensagem = _texto_admin(d.get('mensagem'), 'A resposta', LIM_MENSAGEM)
    with _lock:
        c = _con()
        try:
            row = c.execute('SELECT * FROM sac WHERE id=?', (sid,)).fetchone()
        finally:
            c.close()
    if row is None:
        raise ErroEvento('Mensagem do SAC não encontrada.', 404)
    texto = (f'💬 <b>Resposta do SAC</b> — protocolo <b>{protocolo(sid)}</b>\n\n'
             f'<i>Sua mensagem:</i> {html.escape((row["texto"] or "")[:300])}\n\n{mensagem}')
    try:
        _enviar(row['user_id'], texto)
    except ErroEvento:
        raise
    except Exception as erro:
        _log(f'Falha ao enviar resposta do SAC {sid}: {str(erro)[:120]}')
        raise ErroEvento('Não foi possível enviar a resposta ao cliente (ele pode ter bloqueado o bot).', 502)
    with _lock:
        c = _con()
        try:
            c.execute("UPDATE sac SET status='respondido', resposta=?, respondido_em=? WHERE id=?",
                      (mensagem, _agora(), sid))
            c.commit()
        finally:
            c.close()
    return {'ok': True}


def _acao_sac_status(d):
    sid = _id(d)
    status = str(d.get('status') or '').strip().lower()
    if status not in ('aberto', 'arquivado'):
        raise ErroEvento('Status inválido (use aberto ou arquivado).')
    with _lock:
        c = _con()
        try:
            if c.execute('UPDATE sac SET status=? WHERE id=?', (status, sid)).rowcount != 1:
                raise ErroEvento('Mensagem do SAC não encontrada.', 404)
            c.commit()
        finally:
            c.close()
    return {'ok': True}


ACOES = {
    'config': _acao_config,
    'natal_anunciar': _acao_natal_anunciar,
    'natal_responder': _acao_natal_responder,
    'natal_remover': _acao_natal_remover,
    'premio_salvar': _acao_premio_salvar,
    'premio_remover': _acao_premio_remover,
    'caixa_enviar': _acao_caixa_enviar,
    'sac_responder': _acao_sac_responder,
    'sac_status': _acao_sac_status,
}


def acao(nome, dados, autor=None):
    fn = ACOES.get(str(nome or ''))
    if fn is None:
        raise ErroEvento('Ação desconhecida.')
    if dados is None:
        dados = {}
    if not isinstance(dados, dict):
        raise ErroEvento('Dados inválidos.')
    resultado = fn(dados)
    _log(f'Ação {nome} executada' + (f' por {autor}' if autor else '') + '.')
    return resultado


# ------------------------------------------------------------------ Telegram (cliente)
def instalar_handlers(bot, pode_usar=None):
    """Registra os callbacks ev_* e o comando /sac. Chame ANTES do handler genérico de callbacks do bot.py.

    pode_usar(user_id, chat_id) -> bool: checagem extra (ban, manutenção, grupo reserva). Se devolver False
    o handler para (a própria função avisa o cliente)."""

    cancelar_markup = [[('❌ Cancelar', 'ev_cancelar')]]

    def _responder(call, texto=None, alerta=False):
        try:
            bot.answer_callback_query(call.id, texto, show_alert=alerta)
        except Exception:
            pass

    def _liberado(user_id, chat_id):
        if pode_usar is None:
            return True
        try:
            return bool(pode_usar(user_id, chat_id))
        except Exception as erro:
            _log(f'Falha na checagem de acesso: {erro}')
            return True

    def _e_comando(message):
        return bool(message.text) and message.text.startswith('/')

    def _repassar_comando(message):
        try:
            bot.process_new_messages([message])
        except Exception as erro:
            _log(f'Falha ao repassar comando: {erro}')

    # ---------------- Ano-Novo
    def _pedir_natal(chat_id, user_id):
        if not natal_ativo():
            bot.send_message(chat_id, '🎆 O evento de Ano-Novo não está ativo no momento.')
            return
        atual = pedido_pendente(user_id)
        texto = (f'🎆 <b>Pedido de Ano-Novo</b>\n\nEscreva o que você gostaria de ganhar de Ano-Novo '
                 f'(até {LIM_DESEJO} caracteres).')
        if atual:
            texto += (f'\n\n📝 <b>Seu pedido atual:</b> {html.escape(atual["desejo"])}\n'
                      '<i>Se enviar um novo texto, ele substitui o pedido atual.</i>')
        msg = bot.send_message(chat_id, texto, parse_mode='HTML', reply_markup=_markup(cancelar_markup))
        bot.register_next_step_handler(msg, _receber_desejo)

    def _receber_desejo(message):
        if _e_comando(message):
            _repassar_comando(message)
            return
        if not message.text:
            msg = bot.send_message(message.chat.id, 'Envie seu pedido em texto, por favor. ✍️',
                                   reply_markup=_markup(cancelar_markup))
            bot.register_next_step_handler(msg, _receber_desejo)
            return
        try:
            _pid, editado = registrar_pedido(message.from_user, message.text)
        except ErroEvento as erro:
            msg = bot.send_message(message.chat.id, f'⚠️ {html.escape(erro.msg)}', parse_mode='HTML',
                                   reply_markup=_markup(cancelar_markup))
            if erro.msg.startswith('Seu pedido pode ter') or erro.msg.startswith('Escreva'):
                bot.register_next_step_handler(msg, _receber_desejo)
            return
        bot.send_message(message.chat.id,
                         ('✅ <b>Pedido atualizado!</b>' if editado else '✅ <b>Pedido enviado!</b>') +
                         '\n\nA equipe da loja vai analisar e você será avisado aqui. 🥂🎁',
                         parse_mode='HTML')

    # ---------------- SAC
    def _menu_sac(chat_id, user_id):
        if not sac_ativo():
            bot.send_message(chat_id, '💬 O SAC não está disponível no momento.')
            return
        direto = link_suporte_direto()
        cfg = config()

        def tempo(qual):
            valor = str(cfg.get(f'sac_tempo_{qual}') or '').strip()
            return f'\n⏱ Tempo de resposta: <b>{html.escape(valor)}</b>' if valor else ''

        texto = ('💬 <b>SAC — Fale com a loja</b>\n\nComo você quer ser atendido?\n\n' +
                 (f'💬 <b>Suporte direto</b>\nConversa direto com o nosso atendente.{tempo("direto")}\n\n' if direto else '') +
                 f'🎫 <b>Ticket</b>\nPara dúvidas, comentários ou ajuda. Você escreve aqui no bot, recebe um '
                 f'protocolo e a resposta chega por aqui.{tempo("ticket")}\n\n'
                 '💡 <b>Sugestão</b> ou ⚠️ <b>Reclamação</b>\nConte o que podemos melhorar ou o que deu errado.')
        bot.send_message(chat_id, texto, parse_mode='HTML', reply_markup=_markup([
            *([[('💬 Suporte direto', direto)]] if direto else []),
            [('🎫 Abrir ticket', 'ev_sac:ticket')],
            [('💡 Sugestão', 'ev_sac:sugestao'), ('⚠️ Reclamação', 'ev_sac:reclamacao')],
            [('❌ Cancelar', 'ev_cancelar')]]))

    def _pedir_sac(chat_id, user_id, tipo):
        if not sac_ativo():
            bot.send_message(chat_id, '💬 O SAC não está disponível no momento.')
            return
        if sac_restante(user_id) <= 0:
            bot.send_message(chat_id, f'⚠️ Você já enviou {SAC_MAX_24H} mensagens nas últimas 24 horas. '
                                      'Tente novamente mais tarde.')
            return
        rotulo = {'ticket': 'sua dúvida ou comentário (se for sobre uma compra, diga qual)',
                  'sugestao': 'sua sugestão'}.get(tipo, 'sua reclamação')
        msg = bot.send_message(chat_id, f'{TIPOS_SAC[tipo]}\n\nEscreva {rotulo} em uma única mensagem '
                                        f'(até {LIM_SAC} caracteres).', reply_markup=_markup(cancelar_markup))
        bot.register_next_step_handler(msg, _receber_sac, tipo)

    def _receber_sac(message, tipo):
        if _e_comando(message):
            _repassar_comando(message)
            return
        if not message.text:
            msg = bot.send_message(message.chat.id, 'Envie sua mensagem em texto, por favor. ✍️',
                                   reply_markup=_markup(cancelar_markup))
            bot.register_next_step_handler(msg, _receber_sac, tipo)
            return
        try:
            prot = registrar_sac(message.from_user, tipo, message.text)
        except ErroEvento as erro:
            msg = bot.send_message(message.chat.id, f'⚠️ {html.escape(erro.msg)}', parse_mode='HTML',
                                   reply_markup=_markup(cancelar_markup) if erro.status == 400 else None)
            if erro.status == 400 and sac_ativo():
                bot.register_next_step_handler(msg, _receber_sac, tipo)
            return
        rotulo = {'ticket': 'mensagem', 'sugestao': 'sugestão'}.get(tipo, 'reclamação')
        retorno = ('Nossa equipe vai responder por aqui.' if tipo == 'ticket'
                   else 'Nossa equipe vai analisar e, se necessário, responder por aqui.')
        bot.send_message(message.chat.id, f'✅ <b>Recebemos sua {rotulo}!</b>\n\nProtocolo: <b>{prot}</b>\n'
                                          f'{retorno} Obrigado! 💙',
                         parse_mode='HTML')

    # ---------------- callbacks
    def _callback(call):
        data = call.data or ''
        chat_id = call.message.chat.id
        user_id = call.from_user.id
        if data == 'ev_cancelar':
            try:
                bot.clear_step_handler_by_chat_id(chat_id)
            except Exception:
                pass
            _responder(call, 'Cancelado.')
            try:
                bot.edit_message_text('❌ Cancelado.', chat_id, call.message.message_id)
            except Exception:
                pass
            return
        if call.message.chat.type != 'private':
            _responder(call, 'Use esta opção no privado do bot.', True)
            return
        if not _liberado(user_id, chat_id):
            _responder(call)
            return
        try:
            if data == 'ev_natal_pedir':
                _responder(call)
                _pedir_natal(chat_id, user_id)
            elif data == 'ev_sac':
                _responder(call)
                _menu_sac(chat_id, user_id)
            elif data.startswith('ev_sac:'):
                tipo = data.split(':', 1)[1]
                if tipo not in TIPOS_SAC:
                    _responder(call)
                    return
                _responder(call)
                _pedir_sac(chat_id, user_id, tipo)
            elif data.startswith('ev_caixa:'):
                ok, texto = abrir_caixa(user_id, data.split(':', 1)[1])
                if not ok:
                    _responder(call, re.sub(r'<[^>]+>', '', texto)[:190], True)
                    return
                _responder(call, '🎁 Abrindo...')
                mid = call.message.message_id
                try:
                    bot.edit_message_text('🎆 Abrindo sua caixa... ✨', chat_id, mid)
                    time.sleep(1.2)
                    bot.edit_message_text(f'🎉 <b>Caixa aberta!</b>\n\n{texto}', chat_id, mid, parse_mode='HTML')
                except Exception:
                    bot.send_message(chat_id, f'🎉 <b>Caixa aberta!</b>\n\n{texto}', parse_mode='HTML')
            else:
                _responder(call)
        except Exception as erro:
            _log(f'Erro no callback {data.split(":")[0]}: {erro}')
            _responder(call)

    def _cmd_sac(message):
        if message.chat.type != 'private':
            bot.reply_to(message, 'Use /sac no privado do bot.')
            return
        if not _liberado(message.from_user.id, message.chat.id):
            return
        _menu_sac(message.chat.id, message.from_user.id)

    bot.callback_query_handler(func=lambda c: bool(c.data) and (c.data in ('ev_natal_pedir', 'ev_sac', 'ev_cancelar')
                                                               or c.data.startswith(('ev_caixa:', 'ev_sac:'))))(_callback)
    bot.message_handler(commands=['sac'])(_cmd_sac)
    return {'callback': _callback, 'sac': _cmd_sac, 'receber_desejo': _receber_desejo, 'receber_sac': _receber_sac}
