# -*- coding: utf-8 -*-
"""Bot Pai — servidor de licencas dos bots filhos (roda dentro do bot principal / site).

Fluxo:
  1. O admin gera keys no Telegram:  /gerarkey 30d 5   (5 keys de 30 dias)
  2. O cliente abre  <site>/botpai , cola a key, o token do bot dele, o ID do Telegram e o nome da loja.
  3. O servidor cria o bot filho com um ID primario (ex.: BF-3F9A1C2E) e devolve o link do painel do cliente.
  4. O gerenciador (bot_pai/gerenciador.py), rodando em qualquer maquina, pergunta a API quais bots
     devem estar ligados e liga/desliga cada um sozinho.
  5. Cada bot filho tambem valida a propria licenca pela API, entao pode rodar em qualquer lugar.

Quando a licenca vence, o bot desliga e os dados ficam guardados por 30 dias. Uma key nova no mesmo
ID renova o bot do jeito que estava.

Rotas (POST JSON, atendidas pelo webapp.py):
  /api/botpai/resgatar   {key, token, dono_id, nome_loja, estoque_modo}
  /api/botpai/painel     {bot_id, chave}
  /api/botpai/acao       {bot_id, chave, acao: ligar|desligar|reiniciar}
  /api/botpai/editar     {bot_id, chave, nome_loja?, dono_id?, estoque_modo?, token?}
  /api/botpai/renovar    {bot_id, chave, key}
  /api/botpai/runner     {runner_key, estados, apagados}      (gerenciador)
  /api/botpai/licenca    {bot_id, segredo}                    (bot filho)
  /api/botpai/clientes   {bot_id, chave, busca?, pagina?}     (painel: clientes do filho)
  /api/botpai/comando    {bot_id, chave, tipo, ...}           (painel: mensagem/saldo/banir/desbanir/sincronizar/evento)
  /api/botpai/comandos   {bot_id, chave}                      (painel: ultimos 30 comandos)
  /api/botpai/eventos    {bot_id, chave}                      (painel: Ano-Novo, caixa surpresa e SAC do filho)
  /api/botpai/filho-sync {bot_id, segredo, runner_id, resumo?, clientes?, eventos?, resultados?, loja_porta?}  (bot filho)
  /api/botpai/equipe          {bot_id, chave, op: listar|salvar|remover, ...}   (painel: equipe do dono)
  /api/botpai/equipe-codigo   {bot_id, usuario}           (login da equipe: código pelo bot do filho)
  /api/botpai/equipe-entrar   {bot_id, usuario, codigo}   (login da equipe: devolve a sessão)
  /api/botpai/equipe-sair     {bot_id, equipe_sessao}
  /api/botpai/equipe-filho    {bot_id, segredo, runner_id, usuario_id, op, ...}  (bot filho: menu do /admin)
As rotas do painel aceitam a chave do link ou a sessao da loja principal do dono verificado.
Com `equipe_sessao` (membro da equipe do filho) só passam as rotas/ações mapeadas em
_permitido_membro para as permissões dele; o resto dá 403.
"""
import base64
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from html import escape
from html.parser import HTMLParser
from datetime import datetime

import requests
import pytz

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'database', 'botpai.db')
CRED_PATH = os.path.join(BASE_DIR, 'settings', 'credenciais.json')

DIAS_GUARDAR_DADOS = 30
ONLINE_SEGUNDOS = 120
MODOS_ESTOQUE = ('proprio', 'central', 'rl', 'central_rl')   # rl = API da RL STORE (estoque_rl.py)
_ALFABETO = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
_RE_TOKEN = re.compile(r'^\d{6,12}:[A-Za-z0-9_-]{30,}$')

_lock = threading.RLock()
# Membro da equipe do filho já conferido por tratar() neste pedido (cada thread/pedido tem o seu).
_membro_ctx = contextvars.ContextVar('botpai_membro', default=None)
_tentativas = {}


class ErroBotPai(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


# ------------------------------------------------------------------ banco
def _con():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.executescript('''
        CREATE TABLE IF NOT EXISTS keys (
            codigo TEXT PRIMARY KEY,
            duracao_seg INTEGER NOT NULL,
            criada_em REAL NOT NULL,
            criada_por TEXT,
            usada_em REAL,
            bot_id TEXT,
            revogada INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS bots (
            id TEXT PRIMARY KEY,
            nome_loja TEXT NOT NULL,
            token TEXT NOT NULL,
            username TEXT,
            dono_id TEXT NOT NULL,
            estoque_modo TEXT NOT NULL,
            segredo TEXT NOT NULL,
            painel_hash TEXT NOT NULL,
            criado_em REAL NOT NULL,
            expira_em REAL NOT NULL,
            desejado TEXT DEFAULT 'ligado',
            reiniciar_em REAL DEFAULT 0,
            config_versao INTEGER DEFAULT 1,
            estado_json TEXT DEFAULT '{}',
            visto_em REAL DEFAULT 0,
            apagado_em REAL
        );
        CREATE TABLE IF NOT EXISTS ajustes (
            chave TEXT PRIMARY KEY,
            valor TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS filho_snapshot (
            bot_id TEXT PRIMARY KEY,
            atualizado_em REAL NOT NULL,
            resumo_json TEXT,
            clientes_json TEXT
        );
        CREATE TABLE IF NOT EXISTS filho_comandos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_id TEXT NOT NULL,
            tipo TEXT NOT NULL,
            dados_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pendente',
            resumo TEXT NOT NULL DEFAULT '',
            resultado_json TEXT,
            criado_em REAL NOT NULL,
            enviado_em REAL,
            feito_em REAL
        );
        CREATE INDEX IF NOT EXISTS idx_filho_comandos_bot ON filho_comandos (bot_id, status);
        CREATE TABLE IF NOT EXISTS filho_midias (
            comando_id INTEGER PRIMARY KEY,
            bot_id TEXT NOT NULL,
            imagem BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS filho_eventos (
            bot_id TEXT PRIMARY KEY,
            atualizado_em REAL NOT NULL,
            eventos_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS filho_equipe (
            bot_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            nome TEXT NOT NULL DEFAULT '',
            permissoes_json TEXT NOT NULL DEFAULT '[]',
            criado_em REAL NOT NULL,
            atualizado_em REAL NOT NULL,
            PRIMARY KEY (bot_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS filho_equipe_sessoes (
            hash TEXT PRIMARY KEY,
            bot_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            criado_em REAL NOT NULL,
            expira_em REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_filho_equipe_sessoes ON filho_equipe_sessoes (bot_id, user_id);
    ''')
    colunas = {r['name'] for r in con.execute('PRAGMA table_info(bots)')}
    for nome, tipo in {'config_json': "TEXT DEFAULT '{}'", 'runner_id': "TEXT DEFAULT ''",
                       'lease_ate': 'REAL DEFAULT 0', 'dados_removidos': 'INTEGER DEFAULT 0',
                       'hospedagem': "TEXT DEFAULT 'gerenciada'",
                       'dono_verificado': 'INTEGER DEFAULT 0',
                       'aprovado': 'INTEGER DEFAULT 0',
                       'loja_porta': 'INTEGER DEFAULT 0', 'loja_visto_em': 'REAL DEFAULT 0'}.items():
        if nome not in colunas:
            con.execute(f'ALTER TABLE bots ADD COLUMN {nome} {tipo}')
            if nome == 'dono_verificado':
                # Os cadastros anteriores exigiam login e ID coincidente.
                con.execute('UPDATE bots SET dono_verificado=1')
    con.commit()
    return con


def _sha(texto):
    return hashlib.sha256(str(texto).encode('utf-8')).hexdigest()


def _iguais(a, b):
    return hmac.compare_digest(str(a or ''), str(b or ''))


def _cred():
    try:
        with open(CRED_PATH, 'r', encoding='utf-8-sig') as arquivo:
            return json.load(arquivo)
    except Exception:
        return {}


def _limitar(chave, maximo, janela):
    agora = time.time()
    with _lock:
        hist = [t for t in _tentativas.get(chave, []) if agora - t < janela]
        if len(hist) >= maximo:
            raise ErroBotPai('Muitas tentativas. Aguarde alguns minutos e tente de novo.', 429)
        hist.append(agora)
        _tentativas[chave] = hist


# ------------------------------------------------------------------ util
def parse_duracao(texto):
    """'30d', '12h', '1m' (30 dias), '1a' (365 dias) ou so numero (dias) -> segundos."""
    m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*([hdma]?)\s*', str(texto or '').lower())
    if not m:
        raise ErroBotPai('Duracao invalida. Use por exemplo 12h, 1d, 7d, 30d, 1m ou 1a.')
    valor = float(m.group(1).replace(',', '.'))
    unidade = m.group(2) or 'd'
    segundos = valor * {'h': 3600, 'd': 86400, 'm': 30 * 86400, 'a': 365 * 86400}[unidade]
    if segundos < 3600 or segundos > 5 * 365 * 86400:
        raise ErroBotPai('A duracao deve ficar entre 1 hora e 5 anos.')
    return int(segundos)


def duracao_texto(segundos):
    segundos = int(segundos)
    if segundos % 86400 == 0:
        dias = segundos // 86400
        return f'{dias} dia' + ('s' if dias != 1 else '')
    horas = round(segundos / 3600)
    return f'{horas} hora' + ('s' if horas != 1 else '')


def _data(ts):
    return datetime.fromtimestamp(ts, pytz.timezone('America/Sao_Paulo')).strftime('%d/%m/%Y %H:%M') if ts else '-'


def _status(row, agora=None):
    agora = agora or time.time()
    if row['apagado_em']:
        return 'apagado'
    if row['expira_em'] <= agora:
        return 'vencido'
    return 'ativo'


def _nova_key():
    grupos = [''.join(secrets.choice(_ALFABETO) for _ in range(4)) for _ in range(3)]
    return 'KEY-' + '-'.join(grupos)


def _novo_bot_id(con):
    while True:
        bot_id = 'BF-' + secrets.token_hex(4).upper()
        if not con.execute('SELECT 1 FROM bots WHERE id=?', (bot_id,)).fetchone():
            return bot_id


def _normalizar_key(key):
    return re.sub(r'\s+', '', str(key or '')).upper()


def _validar_dono(dono_id):
    dono_id = str(dono_id or '').strip()
    if not re.fullmatch(r'\d{5,15}', dono_id):
        raise ErroBotPai('Informe o seu ID numerico do Telegram (veja no @userinfobot).')
    return dono_id


def _validar_nome(nome):
    nome = re.sub(r'\s+', ' ', str(nome or '')).strip()
    if not 2 <= len(nome) <= 40:
        raise ErroBotPai('O nome da loja deve ter entre 2 e 40 caracteres.')
    return nome


def _validar_modo(modo):
    modo = str(modo or 'proprio').strip().lower()
    if modo not in MODOS_ESTOQUE:
        raise ErroBotPai('Escolha o estoque: proprio, central ou RL STORE.')
    return modo


def _testar_rl(chave):
    chave = str(chave or '').strip()
    if not re.fullmatch(r'[\x21-\x7e]{8,300}', chave):
        raise ErroBotPai('Cole a chave da RL STORE inteira, sem espaços.')
    import estoque_rl
    try:
        return chave, estoque_rl.testar(chave)
    except estoque_rl.ErroRL as erro:
        raise ErroBotPai(erro.msg, 409 if erro.status in (401, 403) else 503)


def estoque_testar(d, ip, usuario_id=None):
    """Testa a chave digitada ou, sem ela, a que já está salva."""
    con = _con()
    try:
        row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
    finally:
        con.close()
    _limitar(f'estoque_testar:{row["id"]}', 10, 60)
    return _testar_rl(d.get('rl_chave') or json.loads(row['config_json'] or '{}').get('rl_chave'))[1]


def _token_disponivel(token, con, ignorar_bot_id=None):
    token = str(token or '').strip()
    if not _RE_TOKEN.match(token):
        raise ErroBotPai('Token invalido. Copie o token completo que o @BotFather enviou.')
    if _iguais(token.split(':')[0], str(_cred().get('api-bot', '')).strip().split(':')[0]):
        raise ErroBotPai('Esse token e do bot principal. Use o token do SEU bot.')
    for row in con.execute('SELECT id, token FROM bots WHERE apagado_em IS NULL'):
        if row['id'] != ignorar_bot_id and _iguais(row['token'].split(':')[0], token.split(':')[0]):
            raise ErroBotPai('Esse token ja esta cadastrado em outro bot.')
    return token


def _validar_token(token, con, ignorar_bot_id=None):
    token = _token_disponivel(token, con, ignorar_bot_id)
    try:
        resposta = requests.get(f'https://api.telegram.org/bot{token}/getMe', timeout=20)
    except requests.RequestException:
        raise ErroBotPai('Nao consegui falar com o Telegram para validar o token. Tente em alguns minutos.', 503)
    if resposta.status_code in (401, 404):
        raise ErroBotPai('O Telegram recusou esse token. Gere um novo no @BotFather.')
    try:
        dados = resposta.json()
    except ValueError:
        dados = {}
    if resposta.status_code != 200 or not dados.get('ok'):
        raise ErroBotPai('O Telegram nao respondeu agora. Tente validar de novo em alguns minutos.', 503)
    return token, str(dados['result'].get('username') or '')


def _usar_key(con, key, bot_id):
    key = _normalizar_key(key)
    row = con.execute('SELECT * FROM keys WHERE codigo=?', (key,)).fetchone()
    if not row:
        raise ErroBotPai('Key nao encontrada. Confira se copiou certinho.', 404)
    if row['revogada']:
        raise ErroBotPai('Essa key foi cancelada. Fale com o suporte.', 403)
    if row['usada_em']:
        raise ErroBotPai('Essa key ja foi usada.', 409)
    con.execute('UPDATE keys SET usada_em=?, bot_id=? WHERE codigo=?', (time.time(), bot_id, key))
    return int(row['duracao_seg'])


def esta_online(row, agora=None):
    """True quando o processo do filho confirmou polling no Telegram há pouco tempo."""
    agora = agora or time.time()
    estado = json.loads(row['estado_json'] or '{}')
    recente = 0 <= agora - (row['visto_em'] or 0) < ONLINE_SEGUNDOS
    online = (bool(estado.get('rodando')) and recente and bool(estado.get('pronto'))
              and estado.get('fase') == 'conectado')
    return bool(online and _status(row, agora) == 'ativo' and row['desejado'] == 'ligado'
                and (row['lease_ate'] or 0) > agora)


def _resumo_clientes(con, bot_id):
    if con is None:
        con = _con()
        try:
            return _resumo_clientes(con, bot_id)
        finally:
            con.close()
    snap = con.execute('SELECT resumo_json FROM filho_snapshot WHERE bot_id=?', (bot_id,)).fetchone()
    try:
        return json.loads(snap['resumo_json']) if snap and snap['resumo_json'] else None
    except ValueError:
        return None


# ------------------------------------------------------------------ foto do bot no painel
FOTOS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'webapp_avatars')
FOTO_VALIDADE = 12 * 3600
_fotos_baixando = set()


def _arq_foto(bot_id):
    """Mesmo formato de /avatar/ (24 hex), impossível de adivinhar só pelo ID do bot."""
    chave = str(_cred().get('api-bot') or _cred().get('botpai_runner_key') or 'botpai').encode()
    return hmac.new(chave, f'botpai-foto:{bot_id}'.encode(), hashlib.sha256).hexdigest()[:24] + '.jpg'


def _baixar_foto(token, user_id):
    """Foto de perfil de um usuário (ou do próprio bot) pelo token do bot filho, 256x256 JPEG."""
    from io import BytesIO
    from PIL import Image, ImageOps
    base = f'https://api.telegram.org/bot{token}'
    r = requests.get(base + '/getUserProfilePhotos', params={'user_id': int(user_id), 'limit': 1}, timeout=(3, 6)).json()
    fotos = (r.get('result') or {}).get('photos') or [] if r.get('ok') else []
    if not fotos:
        return None
    tamanhos = sorted(fotos[0], key=lambda t: t.get('width', 0))
    escolhida = next((t for t in tamanhos if t.get('width', 0) >= 256), tamanhos[-1])
    info = requests.get(base + '/getFile', params={'file_id': escolhida['file_id']}, timeout=(3, 6)).json()
    if not info.get('ok'):
        return None
    bruto = requests.get(f'https://api.telegram.org/file/bot{token}/{info["result"]["file_path"]}', timeout=(3, 8))
    if bruto.status_code != 200 or len(bruto.content) > 3_000_000:
        return None
    return ImageOps.fit(Image.open(BytesIO(bruto.content)).convert('RGB'), (256, 256), Image.LANCZOS)


def _atualizar_foto(bot_id, token, dono_id, caminho):
    try:
        # Primeiro a foto do próprio bot; sem ela, a do dono.
        imagem = None
        for alvo in (str(token).split(':')[0], dono_id):
            try:
                imagem = _baixar_foto(token, alvo)
            except Exception:
                imagem = None
            if imagem is not None:
                break
        os.makedirs(FOTOS_DIR, exist_ok=True)
        if imagem is None:
            open(caminho + '.sem', 'w').close()  # lembra que não tem foto por FOTO_VALIDADE
            if os.path.exists(caminho):
                os.remove(caminho)
            return
        temp = caminho + '.tmp'
        imagem.save(temp, 'JPEG', quality=86, optimize=True)
        os.replace(temp, caminho)
        if os.path.exists(caminho + '.sem'):
            os.remove(caminho + '.sem')
    except Exception as e:
        print(f'[BOTPAI] foto do bot {bot_id} indisponivel ({type(e).__name__}).', flush=True)
    finally:
        _fotos_baixando.discard(bot_id)


def foto_url(row):
    """URL /avatar/... da foto do bot (ou do dono); baixa em segundo plano quando falta ou está velha."""
    try:
        bot_id, token = row['id'], row['token']
        if not token:
            return ''
        caminho = os.path.join(FOTOS_DIR, _arq_foto(bot_id))
        referencia = caminho if os.path.exists(caminho) else caminho + '.sem'
        velha = not os.path.exists(referencia) or time.time() - os.path.getmtime(referencia) > FOTO_VALIDADE
        if velha and bot_id not in _fotos_baixando:
            _fotos_baixando.add(bot_id)
            threading.Thread(target=_atualizar_foto, args=(bot_id, token, row['dono_id'], caminho),
                             daemon=True).start()
        if os.path.exists(caminho):
            return f'/avatar/{os.path.basename(caminho)}?v={int(os.path.getmtime(caminho))}'
    except Exception:
        pass
    return ''


def _info(row, con=None):
    agora = time.time()
    estado = json.loads(row['estado_json'] or '{}')
    recente = 0 <= agora - (row['visto_em'] or 0) < ONLINE_SEGUNDOS
    processo_ativo = bool(estado.get('rodando')) and recente
    status = _status(row, agora)
    restante = max(0, row['expira_em'] - agora)
    online = esta_online(row, agora)
    fase = ('conectado' if online else estado.get('fase', 'iniciando') if processo_ativo else
            'falha_inicializacao' if recente and estado.get('erro') else 'aguardando_gerenciador')
    if row['desejado'] != 'ligado':
        fase = 'desligando' if processo_ativo else 'desligado'
    erros = {'401': 'O Telegram recusou o token do bot filho.',
             '409': 'O Telegram informou conflito com outra instancia ou webhook deste bot.',
             '429': 'O Telegram limitou as tentativas. Aguarde a reconexao.',
             '502': 'A API do Telegram retornou 502. O processo esta tentando reconectar.',
             'ReadTimeout': 'O Telegram nao respondeu dentro do prazo.',
             'ConnectionError': 'Falha de conexao com o Telegram.'}
    erro = erros.get(str(estado.get('codigo')), 'Falha ao iniciar o bot. Confira execucao.log ou os logs da Square Cloud.') if estado.get('erro') else ''
    config = json.loads(row['config_json'] or '{}')
    gateways = dict(config.get('gateways') or {})
    # Bots antigos só tinham token_mp / pushinpay_token soltos na config.
    if config.get('token_mp') and not gateways.get('mercado_pago'):
        gateways['mercado_pago'] = {'token': config['token_mp']}
    if config.get('pushinpay_token') and not gateways.get('pushinpay'):
        gateways['pushinpay'] = {'token': config['pushinpay_token']}
    # Sem escolha salva, vale o mesmo padrão do gerenciador: primeira gateway antiga configurada.
    gw_ativo = config.get('gateway_ativo', next(
        (g for g in ('mercado_pago', 'pushinpay') if _gateway_completo(gateways, g)), ''))
    return {
        'id': row['id'],
        'nome_loja': row['nome_loja'],
        'username': row['username'],
        'dono_id': row['dono_id'],
        'dono_verificado': bool(row['dono_verificado']),
        'estoque_modo': row['estoque_modo'],
        'hospedagem': row['hospedagem'],
        'status': status,
        'desejado': row['desejado'],
        'online': bool(online),
        'processo_ativo': processo_ativo,
        'estado_processo': fase,
        'erro': erro,
        'expira_em': row['expira_em'],
        'expira_texto': _data(row['expira_em']),
        'dias_restantes': round(restante / 86400, 1),
        'apagar_em_texto': _data(row['expira_em'] + DIAS_GUARDAR_DADOS * 86400) if status == 'vencido' else '',
        'criado_texto': _data(row['criado_em']),
        'criado_em': row['criado_em'],
        'servidor_em': agora,
        'suporte_url': str(_cred().get('link_suporte') or '').strip(),
        'foto_url': foto_url(row),
        'clientes_resumo': _resumo_clientes(con, row['id']),
        'config': {k: v for k, v in config.items() if k not in _SEGREDOS},
        'credenciais_configuradas': {k: bool(config.get(k)) for k in ('token_mp', 'pushinpay_token')},
        # Só diz se cada gateway tem credencial salva; as chaves nunca voltam ao navegador.
        # CPF do pagador só aparece mascarado no painel.
        'pagador': ({'nome': config['pagador']['nome'],
                     'cpf': '***.' + config['pagador']['cpf'][3:6] + '.***-' + config['pagador']['cpf'][-2:]}
                    if config.get('pagador') else None),
        'rl_configurada': bool(config.get('rl_chave')),
        'pagador_padrao': bool(not config.get('pagador') and row['hospedagem'] != 'externa'
                               and _pagador_padrao()),
        'gateways': [{'id': gw, 'nome': nome, 'campos': list(campos),
                      'configurado': _gateway_completo(gateways, gw),
                      'ativo': gw_ativo == gw}
                     for gw, (nome, campos) in GATEWAYS.items()],
    }


def _avisar(token, chat_id, texto):
    try:
        from emojis_transporte import _html
        requests.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=10, json={
            'chat_id': chat_id, 'text': _html(texto), 'parse_mode': 'HTML', 'disable_web_page_preview': True})
    except Exception:
        pass


# ------------------------------------------------------------------ keys (admin)
def gerar_keys(duracao, quantidade=1, criada_por=''):
    segundos = parse_duracao(duracao)
    quantidade = int(quantidade)
    if not 1 <= quantidade <= 50:
        raise ErroBotPai('Gere de 1 a 50 keys por vez.')
    with _lock:
        con = _con()
        try:
            keys = []
            while len(keys) < quantidade:
                key = _nova_key()
                try:
                    con.execute('INSERT INTO keys (codigo, duracao_seg, criada_em, criada_por) VALUES (?,?,?,?)',
                                (key, segundos, time.time(), str(criada_por)))
                    keys.append(key)
                except sqlite3.IntegrityError:
                    continue
            con.commit()
            return keys, segundos
        finally:
            con.close()


def listar_keys(limite=25):
    con = _con()
    try:
        return [dict(r) for r in con.execute('SELECT * FROM keys ORDER BY criada_em DESC LIMIT ?', (int(limite),))]
    finally:
        con.close()


def revogar_key(key):
    with _lock:
        con = _con()
        try:
            cur = con.execute('UPDATE keys SET revogada=1 WHERE codigo=? AND usada_em IS NULL AND revogada=0', (_normalizar_key(key),))
            con.commit()
            return cur.rowcount > 0
        finally:
            con.close()


def listar_bots():
    con = _con()
    try:
        return [_info(r, con) for r in con.execute('SELECT * FROM bots WHERE apagado_em IS NULL ORDER BY criado_em DESC')]
    finally:
        con.close()


def _ajuste(con, chave, padrao=None):
    row = con.execute('SELECT valor FROM ajustes WHERE chave=?', (chave,)).fetchone()
    return json.loads(row['valor']) if row else padrao


def _salvar_ajuste(con, chave, valor):
    con.execute('INSERT INTO ajustes (chave, valor) VALUES (?,?) '
                'ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor', (chave, json.dumps(valor)))


def _hospedagem_local(con, agora):
    """Último contato do gerenciador deste servidor, ou None se ele não estiver respondendo."""
    local = _ajuste(con, 'hospedagem_local')
    return local if local and 0 <= agora - local['visto_em'] < ONLINE_SEGUNDOS else None


def _tem_vaga(row, agora):
    return bool(row['runner_id']) and (row['lease_ate'] or 0) > agora


def painel_admin():
    """Bots filhos com a situação da hospedagem, para o painel do ADM."""
    agora = time.time()
    con = _con()
    try:
        local, bots = _hospedagem_local(con, agora), []
        for row in con.execute('SELECT * FROM bots WHERE apagado_em IS NULL ORDER BY criado_em DESC'):
            fila = (_status(row, agora) == 'ativo' and row['desejado'] == 'ligado'
                    and row['hospedagem'] == 'gerenciada' and not _tem_vaga(row, agora))
            bots.append({**_info(row, con), 'na_fila': fila})
        return {'bots': bots, 'hospedagem': {
            'ativa': bool(local), 'vagas': local['vagas'] if local else 0,
            'memoria_mb': local.get('memoria_mb') if local else None,
            'usadas': sum(_tem_vaga(r, agora) and r['desejado'] == 'ligado' for r in con.execute(
                'SELECT * FROM bots WHERE apagado_em IS NULL AND runner_id=?',
                (local['runner_id'],))) if local else 0}}
    finally:
        con.close()


def ativar_bot(bot_id):
    """ADM libera a vaga de um bot da fila, sem tirar do ar os que já estão ligados."""
    agora = time.time()
    with _lock:
        con = _con()
        try:
            row = con.execute('SELECT * FROM bots WHERE id=? AND apagado_em IS NULL', (str(bot_id or ''),)).fetchone()
            if not row:
                raise ErroBotPai('Bot não encontrado.', 404)
            if _status(row, agora) != 'ativo':
                raise ErroBotPai('A licença deste bot venceu. Renove antes de ativar.', 409)
            if row['hospedagem'] != 'gerenciada':
                raise ErroBotPai('Este bot está configurado para rodar em outra máquina. '
                                 'Troque para hospedagem da equipe no painel do bot.', 409)
            local = _hospedagem_local(con, agora)
            if not local:
                raise ErroBotPai('O gerenciador de bots não está respondendo. Aguarde 1 minuto e tente de novo.', 503)
            # Quem já está no ar também fica aprovado: a vaga nova nunca toma o lugar de outro bot.
            con.execute("UPDATE bots SET aprovado=1 WHERE runner_id=? AND lease_ate>? AND desejado='ligado'",
                        (local['runner_id'], agora))
            con.execute("UPDATE bots SET aprovado=1, desejado='ligado' WHERE id=?", (row['id'],))
            aprovados = con.execute("SELECT COUNT(*) FROM bots WHERE aprovado=1 AND desejado='ligado' "
                                    "AND hospedagem='gerenciada' AND apagado_em IS NULL AND expira_em>?",
                                    (agora,)).fetchone()[0]
            if aprovados > 50:
                raise ErroBotPai('O limite é de 50 bots ligados neste servidor.', 409)
            _salvar_ajuste(con, 'vagas', max(local['vagas'], aprovados))
            con.commit()
        finally:
            con.close()


def desligar_bot(bot_id):
    """ADM desliga um bot e devolve a vaga dele; os dados e a licença continuam."""
    with _lock:
        con = _con()
        try:
            cur = con.execute("UPDATE bots SET desejado='desligado', aprovado=0 WHERE id=? AND apagado_em IS NULL",
                              (str(bot_id or ''),))
            if not cur.rowcount:
                raise ErroBotPai('Bot não encontrado.', 404)
            # A vaga aberta por uma ativação fecha junto; a configurada no servidor continua.
            vagas = _ajuste(con, 'vagas')
            if vagas is not None:
                ligados = con.execute("SELECT COUNT(*) FROM bots WHERE aprovado=1 AND desejado='ligado' "
                                      "AND apagado_em IS NULL").fetchone()[0]
                _salvar_ajuste(con, 'vagas', max(1, min(vagas, ligados)))
            con.commit()
        finally:
            con.close()


def estender_bot(bot_id, duracao):
    segundos = parse_duracao(duracao)
    with _lock:
        con = _con()
        try:
            row = con.execute('SELECT * FROM bots WHERE id=?', (str(bot_id).strip().upper(),)).fetchone()
            if not row or row['apagado_em']:
                raise ErroBotPai('Bot nao encontrado (ou ja apagado).', 404)
            nova = max(time.time(), row['expira_em']) + segundos
            con.execute('UPDATE bots SET expira_em=?, config_versao=config_versao+1 WHERE id=?', (nova, row['id']))
            con.commit()
            return _data(nova)
        finally:
            con.close()


def runner_key():
    """Chave do gerenciador (criada na primeira vez e salva em settings/credenciais.json)."""
    with _lock:
        cred = _cred()
        if not cred.get('api-bot'):
            raise ErroBotPai('Nao foi possivel ler as credenciais principais. Nenhum arquivo foi alterado.', 503)
        chave = str(cred.get('botpai_runner_key') or '').strip()
        if chave:
            return chave
        chave = secrets.token_urlsafe(32)
        cred['botpai_runner_key'] = chave
        with open(CRED_PATH + '.botpai.tmp', 'w', encoding='utf-8') as arquivo:
            json.dump(cred, arquivo, indent=4, ensure_ascii=False)
        os.replace(CRED_PATH + '.botpai.tmp', CRED_PATH)
        return chave


# ------------------------------------------------------------------ cliente
def resgatar(d, ip, url_site, usuario_id=None):
    _limitar(f'resgatar:{ip}', 8, 600)
    nome = _validar_nome(d.get('nome_loja'))
    dono_id = _validar_dono(d.get('dono_id'))
    verificado = usuario_id is not None and str(usuario_id) == dono_id and int(usuario_id) < 10**13
    modo = _validar_modo(d.get('estoque_modo'))
    if modo in ('rl', 'central_rl'):
        raise ErroBotPai('Cadastre o bot primeiro e conecte a RL STORE na aba Loja do painel.')
    if not _normalizar_key(d.get('key')):
        raise ErroBotPai('Cole a key que voce recebeu.')
    con = _con()
    try:
        row_key = con.execute('SELECT usada_em, revogada FROM keys WHERE codigo=?',
                              (_normalizar_key(d.get('key')),)).fetchone()
        if not row_key or row_key['usada_em'] or row_key['revogada']:
            _usar_key(con, d.get('key'), '')
        # A chamada ao Telegram não segura a trava do controle dos bots já ativos.
        token, username = _validar_token(d.get('token'), con)
    finally:
        con.close()
    with _lock:
        con = _con()
        try:
            _token_disponivel(token, con)
            bot_id = _novo_bot_id(con)
            segundos = _usar_key(con, d.get('key'), bot_id)
            chave = secrets.token_urlsafe(24)
            agora = time.time()
            con.execute('''INSERT INTO bots (id, nome_loja, token, username, dono_id, estoque_modo, segredo,
                           painel_hash, criado_em, expira_em) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                        (bot_id, nome, token, username, dono_id, modo, secrets.token_urlsafe(32),
                         _sha(chave), agora, agora + segundos))
            con.execute('UPDATE bots SET dono_verificado=? WHERE id=?', (int(verificado), bot_id))
            con.commit()
        finally:
            con.close()
    link = f'{(url_site or "").rstrip("/")}/botpai#id={bot_id}&k={chave}'
    _avisar(token, dono_id,
            f'✅ <b>Seu bot {escape(nome)} foi cadastrado!</b>\n\nID do bot: <code>{bot_id}</code>\n'
            f'Painel: {link}\n\n⚠️ Guarde este link: ele da acesso ao painel do seu bot. Nao compartilhe.')
    return {'bot_id': bot_id, 'chave': chave, 'painel_url': link, 'username': username,
            'expira_texto': _data(time.time() + segundos)}


def _bot_autenticado(con, d, ip, permitir_apagado=False, usuario_id=None):
    """Painel: link com a chave do bot OU sessão da loja principal do dono já verificado."""
    _limitar(f'painel:{ip}:{str(d.get("bot_id"))[:20]}', 120, 600)
    bot_id = str(d.get('bot_id') or '').strip().upper()
    row = con.execute('SELECT * FROM bots WHERE id=?', (bot_id,)).fetchone()
    ok = bool(row) and _iguais(row['painel_hash'], _sha(d.get('chave') or ''))
    if row and not ok and usuario_id is not None:
        ok = bool(row['dono_verificado']) and _iguais(str(row['dono_id']), str(usuario_id))
    if row and not ok:
        # Membro da equipe: tratar() já conferiu a sessão e a permissão desta rota neste pedido.
        membro = _membro_ctx.get()
        ok = bool(membro) and membro['bot_id'] == row['id']
    if not ok:
        _limitar(f'painel_erro:{ip}', 15, 600)
        raise ErroBotPai('Link do painel invalido. Use o link que voce recebeu ao ativar o bot.', 401)
    if row['apagado_em'] and not permitir_apagado:
        raise ErroBotPai('Os dados deste bot ja foram apagados. Resgate uma key nova para criar outro.', 410)
    return row


def painel(d, ip, usuario_id=None):
    con = _con()
    try:
        return _info(_bot_autenticado(con, d, ip, usuario_id=usuario_id), con)
    finally:
        con.close()


def acao(d, ip, usuario_id=None):
    acao_nome = str(d.get('acao') or '')
    if acao_nome not in ('ligar', 'desligar', 'reiniciar'):
        raise ErroBotPai('Acao invalida.')
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            if acao_nome != 'desligar' and _status(row) != 'ativo':
                raise ErroBotPai('A licenca deste bot venceu. Renove com uma key nova.', 402)
            if acao_nome == 'desligar':
                con.execute("UPDATE bots SET desejado='desligado' WHERE id=?", (row['id'],))
            elif acao_nome == 'ligar':
                con.execute("UPDATE bots SET desejado='ligado' WHERE id=?", (row['id'],))
            else:
                con.execute("UPDATE bots SET desejado='ligado', reiniciar_em=? WHERE id=?", (time.time(), row['id']))
            con.commit()
            return _info(con.execute('SELECT * FROM bots WHERE id=?', (row['id'],)).fetchone(), con)
        finally:
            con.close()


def editar(d, ip, usuario_id=None):
    token_validado = None
    if str(d.get('token') or '').strip():
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            if not _iguais(str(d['token']).strip(), row['token']):
                token_validado = _validar_token(d['token'], con, ignorar_bot_id=row['id'])
        finally:
            con.close()
    rl_chave = str(d.get('rl_chave') or '').strip()
    if rl_chave:
        con = _con()
        try:
            _bot_autenticado(con, d, ip, usuario_id=usuario_id)
        finally:
            con.close()
        rl_chave = _testar_rl(rl_chave)[0]   # chave errada nunca é salva
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            campos, config = {}, json.loads(row['config_json'] or '{}')
            if d.get('nome_loja') is not None:
                campos['nome_loja'] = _validar_nome(d.get('nome_loja'))
            novo_dono = None
            if d.get('dono_id') is not None:
                novo_dono = _validar_dono(d.get('dono_id'))
                if novo_dono != row['dono_id']:
                    # Trocar o dono desfaz a vinculação: o novo ID precisa confirmar o código
                    # no Telegram antes de usar o saldo central ou aparecer na revenda.
                    campos['dono_id'] = novo_dono
                    campos['dono_verificado'] = 0
                    # A chave da RL gasta o saldo do dono antigo: não passa para o novo.
                    if config.pop('rl_chave', None):
                        campos['config_json'] = json.dumps(config)
                else:
                    novo_dono = None
            if d.get('estoque_modo') is not None:
                campos['estoque_modo'] = _validar_modo(d.get('estoque_modo'))
            if 'hospedagem' in d:
                if d['hospedagem'] not in ('gerenciada', 'externa'):
                    raise ErroBotPai('Escolha hospedagem da equipe ou externa.')
                campos['hospedagem'] = d['hospedagem']
            if isinstance(d.get('config'), dict):
                for k in ('suporte', 'imagem_url', 'token_mp', 'pushinpay_token'):
                    if k in d['config']:
                        valor = str(d['config'][k] or '').strip()
                        if len(valor) > 2000:
                            raise ErroBotPai('Configuracao muito longa.')
                        if k in ('suporte', 'imagem_url') and valor and not valor.startswith('https://'):
                            raise ErroBotPai('Use uma URL https:// para suporte e imagem.')
                        config[k] = valor
                if 'markup_percentual' in d['config']:
                    try:
                        valor = float(d['config']['markup_percentual'])
                        if not 0 <= valor <= 10000:
                            raise ValueError()
                    except (ValueError, TypeError):
                        raise ErroBotPai('Margem invalida (0 a 10000%).')
                    config['markup_percentual'] = valor
                _aplicar_config_avancada(config, d['config'])
                campos['config_json'] = json.dumps(config)
            if rl_chave:
                config['rl_chave'] = rl_chave
                campos['config_json'] = json.dumps(config)
            modo = campos.get('estoque_modo', row['estoque_modo'])
            if modo in ('rl', 'central_rl') and not config.get('rl_chave'):
                if 'estoque_modo' in campos and not novo_dono:
                    raise ErroBotPai('Informe a chave da RL STORE para usar o estoque deles.')
                campos['estoque_modo'] = 'proprio' if modo == 'rl' else 'central'
            if token_validado:
                campos['token'] = _token_disponivel(token_validado[0], con, ignorar_bot_id=row['id'])
                campos['username'] = token_validado[1]
            if campos:
                sets = ', '.join(f'{k}=?' for k in campos)
                con.execute(f'UPDATE bots SET {sets}, config_versao=config_versao+1 WHERE id=?',
                            (*campos.values(), row['id']))
                con.commit()
                if novo_dono:
                    _codigos_dono.pop(row['id'], None)
            atual = con.execute('SELECT * FROM bots WHERE id=?', (row['id'],)).fetchone()
        finally:
            con.close()
    if novo_dono:
        _avisar(atual['token'], novo_dono,
                f'👑 Você agora é o dono do bot <b>{escape(atual["nome_loja"])}</b> no Bot Pai.\n\n'
                'Para vincular à loja principal, abra o painel do bot e toque em <b>Enviar código</b>.')
    return _info(atual)


# ------------------------------------------------------------------ configurações avançadas do filho
# Gateways que o bot filho sabe usar (mesmos nomes de settings/credenciais.json do bot).
GATEWAYS = {
    'mercado_pago': ('Mercado Pago', ('token',)),
    'pushinpay': ('PushinPay', ('token',)),
    'misticpay': ('MisticPay', ('client_id', 'client_secret')),
    'virtualpay': ('VirtualPay', ('client_id', 'client_secret')),
    'nexget': ('NexGet', ('authorization', 'api_secret')),
}
_SEGREDOS = ('token_mp', 'pushinpay_token', 'gateways', 'pagador', 'rl_chave')


def _cpf_valido(cpf):
    if len(cpf) != 11 or not cpf.isdigit() or cpf == cpf[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(cpf[i]) * (tamanho + 1 - i) for i in range(tamanho))
        if (soma * 10 % 11) % 10 != int(cpf[tamanho]):
            return False
    return True


def _aplicar_pagador(config, entrada):
    """Nome e CPF usados como pagador nas cobranças PIX (MisticPay/PushinPay)."""
    nome = re.sub(r'\s+', ' ', str(entrada.get('pagador_nome') or '')).strip()
    cpf = re.sub(r'\D', '', str(entrada.get('pagador_cpf') or ''))
    if entrada.get('pagador_remover'):
        config.pop('pagador', None)
        return
    if not nome and not cpf:
        return  # campos vazios = manter o que já estava salvo
    atual = dict(config.get('pagador') or {})
    if nome:
        if not 3 <= len(nome) <= 80 or not re.fullmatch(r"[A-Za-zÀ-ÿ' .-]+", nome):
            raise ErroBotPai('Nome do pagador: use só letras (3 a 80 caracteres).')
        atual['nome'] = nome
    if cpf:
        if not _cpf_valido(cpf):
            raise ErroBotPai('CPF do pagador inválido. Confira os 11 dígitos.')
        atual['cpf'] = cpf
    if not atual.get('nome') or not atual.get('cpf'):
        raise ErroBotPai('Informe o nome e o CPF do pagador.')
    config['pagador'] = atual


def _id_chat(valor, nome):
    """ID de usuário, grupo ou canal do Telegram (canais costumam começar com -100)."""
    valor = str(valor or '').strip()
    if not valor:
        return ''
    if not re.fullmatch(r'-?\d{5,16}', valor):
        raise ErroBotPai(f'{nome}: use o ID numérico (ex.: -1001234567890 para canal ou grupo).')
    return valor


def _link_telegram(valor, nome):
    """Link t.me (público ou convite) ou @usuario; devolve sempre https://t.me/..."""
    valor = str(valor or '').strip()
    if not valor:
        return ''
    if re.fullmatch(r'@[A-Za-z0-9_]{4,32}', valor):
        return 'https://t.me/' + valor[1:]
    m = re.fullmatch(r'(?:https?://)?(?:t\.me|telegram\.me)/(\+[A-Za-z0-9_-]{8,64}|joinchat/[A-Za-z0-9_-]{8,64}'
                     r'|[A-Za-z0-9_]{4,32})/?', valor, re.IGNORECASE)
    if not m:
        raise ErroBotPai(f'{nome}: use um link do Telegram (https://t.me/...) ou @usuario.')
    return 'https://t.me/' + m.group(1)


def _link_privado(link):
    return '/+' in link or '/joinchat/' in link


def _emojis_premium(valor):
    """'🎉 = 5368...' por linha (ou dict) -> {emoji: id}; no máximo 60."""
    if isinstance(valor, dict):
        itens = list(valor.items())
    else:
        itens = []
        for linha in str(valor or '').splitlines():
            linha = linha.strip()
            if not linha:
                continue
            m = re.fullmatch(r'([^\s=:]{1,8})\s*(?:=|:|\s)\s*(\d{5,25})', linha)
            if not m:
                raise ErroBotPai(f'Emoji premium inválido: "{linha[:40]}". Use: 🎉 = 5368324170671202286')
            itens.append(m.groups())
    emojis = {}
    for emoji, emoji_id in itens:
        emoji, emoji_id = str(emoji).strip(), str(emoji_id).strip()
        if not emoji or emoji.isascii() or len(emoji) > 8 or not re.fullmatch(r'\d{5,25}', emoji_id):
            raise ErroBotPai('Emoji premium inválido. Use: 🎉 = 5368324170671202286')
        emojis[emoji] = emoji_id
    if len(emojis) > 60:
        raise ErroBotPai('No máximo 60 emojis premium.')
    return emojis


def _aplicar_boas_vindas(config, entrada):
    """Aviso de novo cliente no canal de vendas/referências."""
    if 'boas_vindas_texto' in entrada:
        texto = sanitizar_html(str(entrada['boas_vindas_texto'] or '').strip())
        if len(texto) > 1500:
            raise ErroBotPai('Mensagem de boas-vindas: no máximo 1500 caracteres.')
        config['boas_vindas_texto'] = texto
    if 'boas_vindas_emojis' in entrada:
        config['boas_vindas_emojis'] = _emojis_premium(entrada['boas_vindas_emojis'])
    if 'boas_vindas_foto' in entrada:
        config['boas_vindas_foto'] = bool(entrada['boas_vindas_foto'])
    if 'boas_vindas_ativo' in entrada:
        config['boas_vindas_ativo'] = bool(entrada['boas_vindas_ativo'])
        if config['boas_vindas_ativo'] and not config.get('canal_vendas'):
            raise ErroBotPai('Para avisar novos clientes, salve antes o canal de vendas/referências em Equipe e canais.')


DESTINOS_ENTRADA = ('referencia', 'outro', 'nenhum')


def _aplicar_entrada(config, entrada):
    """Entrada obrigatória: o cliente precisa entrar num canal/grupo e/ou iniciar o bot reserva."""
    campos = ('entrada_obrigatoria', 'entrada_destino', 'entrada_link', 'entrada_id', 'entrada_bot')
    if not any(c in entrada for c in campos):
        return
    destino = str(entrada.get('entrada_destino', config.get('entrada_destino')) or 'outro')
    if destino not in DESTINOS_ENTRADA:
        raise ErroBotPai('Entrada obrigatória: destino inválido.')
    if 'entrada_link' in entrada:
        config['entrada_link'] = _link_telegram(entrada['entrada_link'], 'Link do canal/grupo')
    if 'entrada_id' in entrada:
        config['entrada_id'] = _id_chat(entrada['entrada_id'], 'ID do canal/grupo')
    if 'entrada_bot' in entrada:
        bot_link = _link_telegram(entrada['entrada_bot'], 'Bot reserva')
        if bot_link and (_link_privado(bot_link) or not bot_link.lower().endswith('bot')):
            raise ErroBotPai('Bot reserva: informe o @ de um bot (o usuário termina com "bot").')
        config['entrada_bot'] = bot_link
    config['entrada_destino'] = destino
    if 'entrada_obrigatoria' in entrada:
        config['entrada_obrigatoria'] = bool(entrada['entrada_obrigatoria'])
    if not config.get('entrada_obrigatoria'):
        return
    if destino == 'nenhum':
        if not config.get('entrada_bot'):
            raise ErroBotPai('Entrada obrigatória: informe o bot reserva ou um canal/grupo.')
        return
    if not config.get('entrada_link'):
        raise ErroBotPai('Entrada obrigatória: informe o link do canal/grupo (é o botão que o cliente toca).')
    if destino == 'referencia' and not config.get('canal_vendas'):
        raise ErroBotPai('Entrada obrigatória: salve antes o ID do canal de vendas/referências em Equipe e canais.')
    if destino == 'outro' and _link_privado(config['entrada_link']) and not config.get('entrada_id'):
        raise ErroBotPai('Link de convite privado: informe também o ID do canal/grupo (ex.: -1001234567890).')


def _numero(valor, nome, minimo, maximo):
    try:
        numero = float(str(valor).replace(',', '.'))
    except (TypeError, ValueError):
        raise ErroBotPai(f'{nome}: informe um número.')
    if not minimo <= numero <= maximo:
        raise ErroBotPai(f'{nome}: use um valor entre {minimo:g} e {maximo:g}.')
    return numero


def _aplicar_config_avancada(config, entrada):
    """Valida e grava admins, canais, PIX e gateways vindos do painel."""
    _aplicar_pagador(config, entrada)
    if 'admins' in entrada:
        brutos = entrada['admins']
        if isinstance(brutos, str):
            brutos = re.split(r'[\s,;]+', brutos)
        if not isinstance(brutos, list):
            raise ErroBotPai('Admins: envie uma lista de IDs.')
        admins = []
        for item in brutos:
            item = str(item or '').strip()
            if not item:
                continue
            if not re.fullmatch(r'\d{5,15}', item):
                raise ErroBotPai(f'Admin inválido: {item[:20]}. Use o ID numérico do Telegram.')
            if item not in admins:
                admins.append(item)
        if len(admins) > 30:
            raise ErroBotPai('No máximo 30 admins.')
        config['admins'] = admins
    for chave, nome in (('canal_log', 'Canal de logs'), ('canal_vendas', 'Canal de vendas')):
        if chave in entrada:
            config[chave] = _id_chat(entrada[chave], nome)
    _aplicar_entrada(config, entrada)
    _aplicar_boas_vindas(config, entrada)
    for chave in ('pix_automatico', 'pix_manual'):
        if chave in entrada:
            config[chave] = bool(entrada[chave])
    limites = {'min_pix': ('Depósito mínimo', 0.01, 100000), 'max_pix': ('Depósito máximo', 0.01, 1000000),
               'expiracao_pix': ('Expiração do PIX', 1, 1440), 'bonus_pix': ('Bônus do PIX (%)', 0, 500),
               'bonus_pix_min': ('Valor mínimo para bônus', 0, 100000)}
    for chave, (nome, minimo, maximo) in limites.items():
        if chave in entrada and str(entrada[chave]).strip() != '':
            config[chave] = _numero(entrada[chave], nome, minimo, maximo)
    if float(config.get('min_pix', 0) or 0) > float(config.get('max_pix', 10**9) or 10**9):
        raise ErroBotPai('O depósito mínimo não pode ser maior que o máximo.')
    gateways = config.setdefault('gateways', {})
    # Compatibilidade com os campos antigos do painel (token_mp / pushinpay_token).
    for antigo, gw in (('token_mp', 'mercado_pago'), ('pushinpay_token', 'pushinpay')):
        if config.get(antigo) and (str(entrada.get(antigo) or '').strip()
                                   or not gateways.get(gw, {}).get('token')):
            gateways.setdefault(gw, {})['token'] = config[antigo]
    novos = entrada.get('gateways')
    if 'gateway_ativo' not in config:
        config['gateway_ativo'] = next(
            (gw for gw in ('mercado_pago', 'pushinpay') if _gateway_completo(gateways, gw)), '')
    if isinstance(novos, dict):
        for gw, campos in novos.items():
            if gw not in GATEWAYS or not isinstance(campos, dict):
                continue
            atual = gateways.setdefault(gw, {})
            if campos.get('remover'):
                gateways.pop(gw, None)
                if config.get('gateway_ativo') == gw:
                    config['gateway_ativo'] = ''
                    config['pix_automatico'] = False  # sem gateway, não há PIX automático
                continue
            for campo in GATEWAYS[gw][1]:
                valor = str(campos.get(campo) or '').strip()
                if valor:  # campo vazio = manter o que já estava salvo
                    if len(valor) > 1000:
                        raise ErroBotPai('Credencial muito longa.')
                    atual[campo] = valor
            if not atual:
                gateways.pop(gw, None)
    config['token_mp'] = gateways.get('mercado_pago', {}).get('token', '')
    config['pushinpay_token'] = gateways.get('pushinpay', {}).get('token', '')
    if 'gateway_ativo' in entrada:
        gw = str(entrada['gateway_ativo'] or '').strip()
        if gw and gw not in GATEWAYS:
            raise ErroBotPai('Gateway inválido.')
        if gw and not _gateway_completo(gateways, gw):
            raise ErroBotPai(f'Salve as credenciais do {GATEWAYS[gw][0]} antes de ativá-lo.')
        config['gateway_ativo'] = gw
    if config.get('pix_automatico') and not _gateway_completo(gateways, config.get('gateway_ativo', '')):
        raise ErroBotPai('Para ligar o PIX automático, escolha um gateway ativo com credenciais salvas.')


def _gateway_completo(gateways, gw):
    if gw not in GATEWAYS:
        return False
    dados = gateways.get(gw) or {}
    return all(dados.get(campo) for campo in GATEWAYS[gw][1])


# ------------------------------------------------------------------ vincular dono por código no Telegram
_codigos_dono = {}


def _enviar_telegram(token, chat_id, texto):
    from emojis_transporte import _html
    try:
        resposta = requests.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=10, json={
            'chat_id': chat_id, 'text': _html(texto), 'parse_mode': 'HTML'})
        return resposta.status_code == 200
    except requests.RequestException:
        return False


def vincular_codigo(d, ip, usuario_id=None):
    """Manda um código de 6 dígitos para o Telegram do dono (pelo bot principal ou pelo bot filho)."""
    _limitar(f'vincular_codigo:{ip}', 6, 600)
    con = _con()
    try:
        row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
    finally:
        con.close()
    _limitar(f'vincular_codigo_bot:{row["id"]}', 4, 600)
    codigo = f'{secrets.randbelow(10**6):06d}'
    texto = (f'🔐 Código para vincular o bot <b>{escape(row["nome_loja"])}</b> à loja principal: '
             f'<code>{codigo}</code>\n\nVale por 10 minutos. Se não foi você, ignore esta mensagem.')
    enviado = False
    for token in (str(_cred().get('api-bot') or '').strip(), row['token']):
        if token and _enviar_telegram(token, row['dono_id'], texto):
            enviado = True
            break
    if not enviado:
        raise ErroBotPai(f'Não consegui enviar mensagem para o ID {row["dono_id"]}. Abra o seu bot '
                         f'(@{row["username"]}) ou a loja principal no Telegram, toque em Iniciar e tente de novo. '
                         'Se o ID estiver errado, corrija o campo "ID do dono" e salve.', 409)
    with _lock:
        con = _con()
        try:
            atual = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            if atual['dono_id'] != row['dono_id'] or atual['config_versao'] != row['config_versao']:
                raise ErroBotPai('O cadastro mudou durante o envio. Peça um novo código.', 409)
        finally:
            con.close()
        _codigos_dono[row['id']] = {'h': _sha(codigo + row['dono_id']), 'exp': time.time() + 600, 'tent': 0}
    return {'enviado': True, 'dono_id': row['dono_id']}


def vincular_confirmar(d, ip, usuario_id=None):
    codigo = re.sub(r'\D', '', str(d.get('codigo') or ''))
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            pedido = _codigos_dono.get(row['id'])
            if not pedido or pedido['exp'] < time.time():
                raise ErroBotPai('Código expirado. Toque em "Enviar código" de novo.', 410)
            pedido['tent'] += 1
            if pedido['tent'] > 5:
                _codigos_dono.pop(row['id'], None)
                raise ErroBotPai('Muitas tentativas. Peça um novo código.', 429)
            if len(codigo) != 6 or not _iguais(pedido['h'], _sha(codigo + row['dono_id'])):
                raise ErroBotPai('Código incorreto. Confira a mensagem no Telegram.', 403)
            _codigos_dono.pop(row['id'], None)
            con.execute('UPDATE bots SET dono_verificado=1,config_versao=config_versao+1 WHERE id=?', (row['id'],))
            con.commit()
            return _info(con.execute('SELECT * FROM bots WHERE id=?', (row['id'],)).fetchone(), con)
        finally:
            con.close()


def renovar(d, ip, usuario_id=None):
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            segundos = _usar_key(con, d.get('key'), row['id'])
            nova = max(time.time(), row['expira_em']) + segundos
            con.execute("UPDATE bots SET expira_em=?, desejado='ligado', config_versao=config_versao+1 WHERE id=?",
                        (nova, row['id']))
            con.commit()
            return _info(con.execute('SELECT * FROM bots WHERE id=?', (row['id'],)).fetchone(), con)
        finally:
            con.close()


# ------------------------------------------------------------------ gerenciador e bot filho
def _normalizar_estado(estado):
    fase = str(estado.get('fase') or 'iniciando')
    if fase not in ('iniciando', 'conectado', 'falha_telegram', 'falha_inicializacao', 'parado'):
        fase = 'iniciando'
    codigo = str(estado.get('codigo') or '')
    if not re.fullmatch(r'\d{3}|ReadTimeout|ConnectionError|ConnectTimeout|Timeout', codigo):
        codigo = ''
    return {'rodando': bool(estado.get('rodando')), 'erro': bool(estado.get('erro')),
            'fase': fase, 'pronto': fase == 'conectado' and bool(estado.get('pronto')), 'codigo': codigo}


def runner_sync(d, url_site):
    esperada = str(_cred().get('botpai_runner_key') or '')
    if not esperada or not _iguais(esperada, d.get('runner_key')):
        raise ErroBotPai('Chave do gerenciador invalida.', 401)
    runner_id = _validar_runner(d)
    try:
        capacidade = int(d.get('capacidade', 50))
        if not 1 <= capacidade <= 50:
            raise ValueError()
    except (TypeError, ValueError):
        raise ErroBotPai('Capacidade do gerenciador deve ser de 1 a 50 bots.')
    agora = time.time()
    estados = d.get('estados') if isinstance(d.get('estados'), dict) else {}
    apagados = [str(x) for x in (d.get('apagados') or [])][:200]
    with _lock:
        con = _con()
        try:
            for bot_id, estado in estados.items():
                if isinstance(estado, dict):
                    estado = _normalizar_estado(estado)
                    con.execute('UPDATE bots SET estado_json=?, visto_em=? WHERE id=? AND runner_id=?',
                                (json.dumps(estado), agora, str(bot_id), runner_id))
            for bot_id in apagados:
                con.execute('UPDATE bots SET dados_removidos=1 WHERE id=? AND apagado_em IS NOT NULL', (bot_id,))
            if runner_id.startswith('local-'):
                capacidade = min(50, max(capacidade, int(_ajuste(con, 'vagas', 0))))
                memoria = d.get('memoria_mb')
                _salvar_ajuste(con, 'hospedagem_local', {
                    'runner_id': runner_id, 'visto_em': agora, 'vagas': capacidade,
                    'memoria_mb': memoria if type(memoria) is int else None})
            ligar, apagar = [], []
            for row in con.execute('SELECT * FROM bots ORDER BY aprovado DESC, (runner_id=?) DESC, criado_em', (runner_id,)).fetchall():
                status = _status(row, agora)
                if status == 'ativo' and row['desejado'] == 'ligado' and row['hospedagem'] == 'gerenciada':
                    if len(ligar) < capacidade and _reservar_runner(con, row, runner_id, agora):
                        ligar.append(_config_filho(row))
                elif (status == 'apagado' or (status == 'vencido' and agora - row['expira_em'] > DIAS_GUARDAR_DADOS * 86400)):
                    if not row['apagado_em']:
                        con.execute('UPDATE bots SET apagado_em=? WHERE id=?', (agora, row['id']))
                    if not row['dados_removidos'] and row['runner_id'] == runner_id:
                        apagar.append(row['id'])
            con.commit()
            return {'bots': ligar, 'apagar': apagar, 'api_url': (url_site or '').rstrip('/'), 'servidor_em': agora}
        finally:
            con.close()


def licenca(d):
    bot_id = str(d.get('bot_id') or '').strip().upper()
    con = _con()
    try:
        row = con.execute('SELECT * FROM bots WHERE id=?', (bot_id,)).fetchone()
    finally:
        con.close()
    if not row or not _iguais(row['segredo'], d.get('segredo')):
        return {'valido': False, 'motivo': 'Bot nao cadastrado no Bot Pai.'}
    status = _status(row)
    if status != 'ativo':
        return {'valido': False, 'motivo': f'Licenca {status}. Renove pelo painel do Bot Pai.'}
    if row['desejado'] != 'ligado':
        return {'valido': False, 'motivo': 'Bot desligado pelo dono no painel do Bot Pai.'}
    if not _iguais(row['runner_id'], d.get('runner_id')) or row['lease_ate'] <= time.time():
        return {'valido': False, 'motivo': 'Esta instancia nao tem uma concessao de hospedagem ativa.'}
    return {'valido': True, 'expira_em': row['expira_em'], 'nome_loja': row['nome_loja'],
            'estoque_modo': row['estoque_modo'], 'servidor_em': time.time(), 'lease_ate': row['lease_ate']}


def _validar_runner(d):
    runner_id = str(d.get('runner_id') or '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', runner_id):
        raise ErroBotPai('Identificador do gerenciador invalido.')
    return runner_id


def _reservar_runner(con, row, runner_id, agora):
    if row['runner_id'] and row['runner_id'] != runner_id and row['lease_ate'] > agora:
        return False
    con.execute('UPDATE bots SET runner_id=?, lease_ate=? WHERE id=?',
                (runner_id, agora + 90, row['id']))
    return True


def _pagador_padrao():
    """Pagador da loja principal (settings/credenciais.json, fora do git), se válido."""
    pagador = _cred().get('pagador_fixo') or {}
    nome, cpf = str(pagador.get('nome') or '').strip(), str(pagador.get('cpf') or '').strip()
    return {'nome': nome, 'cpf': cpf} if nome and _cpf_valido(cpf) else None


def salvar_pagador_padrao(nome, cpf):
    """Grava (ou remove, com nome=None) o pagador padrão e reinicia os filhos que o herdam."""
    with _lock:
        dados = _cred()
        if nome is None:
            dados.pop('pagador_fixo', None)
        else:
            dados['pagador_fixo'] = {'nome': nome, 'cpf': cpf}
        temp = CRED_PATH + '.pagador.tmp'
        with open(temp, 'w', encoding='utf-8') as arquivo:
            json.dump(dados, arquivo, indent=4, ensure_ascii=False)
        os.replace(temp, CRED_PATH)
        if os.path.exists(DB_PATH):
            con = _con()
            try:
                # Só reinicia quem usa o padrão: hospedagem da equipe e sem pagador próprio.
                for row in con.execute("SELECT id, config_json FROM bots WHERE apagado_em IS NULL "
                                       "AND hospedagem != 'externa'").fetchall():
                    if not json.loads(row['config_json'] or '{}').get('pagador'):
                        con.execute('UPDATE bots SET config_versao=config_versao+1 WHERE id=?', (row['id'],))
                con.commit()
            finally:
                con.close()


def _config_filho(row):
    config = json.loads(row['config_json'] or '{}')
    # Sem pagador próprio, o filho usa o da loja principal. Nunca vai para máquinas externas
    # (gerenciador individual de cliente), só para a hospedagem da equipe.
    if not config.get('pagador') and row['hospedagem'] != 'externa':
        padrao = _pagador_padrao()
        if padrao:
            config['pagador'] = padrao
    return {**{k: row[k] for k in ('id', 'token', 'username', 'dono_id', 'nome_loja',
                                  'estoque_modo', 'segredo', 'expira_em', 'reiniciar_em')},
            'versao': row['config_versao'], 'config': config}


def instancia(d, ip, url_site):
    """Runner individual: só recebe o próprio bot; nunca a chave mestre de hospedagem."""
    runner_id = _validar_runner(d)
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, permitir_apagado=True)
            agora = time.time()
            if row['apagado_em'] or agora - row['expira_em'] > DIAS_GUARDAR_DADOS * 86400:
                con.execute('UPDATE bots SET apagado_em=COALESCE(apagado_em,?) WHERE id=?', (agora, row['id']))
                if row['id'] in (d.get('apagados') or []):
                    con.execute('UPDATE bots SET dados_removidos=1 WHERE id=?', (row['id'],))
                    apagar = []
                else:
                    apagar = [] if row['dados_removidos'] else [row['id']]
                con.commit()
                return {'bots': [], 'apagar': apagar, 'api_url': (url_site or '').rstrip('/'), 'servidor_em': agora}
            estado = d.get('estados', {}).get(row['id'], {}) if isinstance(d.get('estados'), dict) else {}
            if isinstance(estado, dict) and row['runner_id'] == runner_id:
                estado = _normalizar_estado(estado)
                con.execute('UPDATE bots SET estado_json=?, visto_em=? WHERE id=?',
                            (json.dumps(estado), agora, row['id']))
            bots = []
            if _status(row) == 'ativo' and row['desejado'] == 'ligado':
                if row['hospedagem'] != 'externa':
                    raise ErroBotPai('No painel, selecione hospedagem externa para usar um gerenciador individual.', 409)
                if not _reservar_runner(con, row, runner_id, agora):
                    raise ErroBotPai('Este bot ja esta em outra maquina. Pare o outro gerenciador e aguarde 90 segundos.', 409)
                bots = [_config_filho(row)]
            con.commit()
            return {'bots': bots, 'apagar': [], 'api_url': (url_site or '').rstrip('/'), 'servidor_em': agora}
        finally:
            con.close()


def dono_por_segredo(segredo):
    """Para a API de estoque central: segredo de um bot filho ativo (modo central) -> ID do dono."""
    segredo = str(segredo or '').strip()
    if len(segredo) < 30 or not os.path.exists(DB_PATH):
        return None
    con = _con()
    try:
        for row in con.execute("SELECT * FROM bots WHERE estoque_modo IN ('central','central_rl') AND dono_verificado=1 AND apagado_em IS NULL"):
            if _iguais(row['segredo'], segredo) and _status(row) == 'ativo' and row['desejado'] == 'ligado':
                return row['dono_id']
    finally:
        con.close()
    return None


def vincular_dono(d, ip, usuario_id):
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip)
            if usuario_id is None or str(usuario_id) != row['dono_id'] or int(usuario_id) >= 10**13:
                raise ErroBotPai('Entre na loja principal com o Telegram do dono informado para vincular o saldo central.', 403)
            con.execute('UPDATE bots SET dono_verificado=1,config_versao=config_versao+1 WHERE id=?', (row['id'],))
            con.commit()
            return _info(con.execute('SELECT * FROM bots WHERE id=?', (row['id'],)).fetchone(), con)
        finally:
            con.close()


def pagador_filho(d):
    """/pagador digitado no bot filho: grava o pagador próprio da loja (config do Bot Pai).

    O filho se autentica com a licença (bot_id/segredo/runner_id) e informa quem digitou;
    só o dono da loja ou um admin dela pode trocar."""
    if not isinstance(d, dict):
        raise ErroBotPai('Envie um objeto JSON.')
    if not licenca(d).get('valido'):
        raise ErroBotPai('Bot sem licença ativa.', 403)
    usuario = str(d.get('usuario_id') or '').strip()
    with _lock:
        con = _con()
        try:
            row = con.execute('SELECT * FROM bots WHERE id=?', (str(d.get('bot_id')).strip().upper(),)).fetchone()
            config = json.loads(row['config_json'] or '{}')
            admins = [str(a) for a in config.get('admins') or []]
            if not usuario or (usuario != str(row['dono_id']) and usuario not in admins):
                raise ErroBotPai('Só o dono ou um admin da loja pode definir o pagador.', 403)
            if d.get('remover'):
                _aplicar_pagador(config, {'pagador_remover': True})
            else:
                _aplicar_pagador(config, {'pagador_nome': d.get('nome'), 'pagador_cpf': d.get('cpf')})
            con.execute('UPDATE bots SET config_json=?, config_versao=config_versao+1 WHERE id=?',
                        (json.dumps(config), row['id']))
            con.commit()
        finally:
            con.close()
    return {'ok': True}


def emojis_filho(d):
    """Emojis premium mandados ao bot filho pelo dono/admin: entram no mapa das boas-vindas."""
    if not isinstance(d, dict):
        raise ErroBotPai('Envie um objeto JSON.')
    if not licenca(d).get('valido'):
        raise ErroBotPai('Bot sem licença ativa.', 403)
    novos = _emojis_premium(d.get('emojis') if isinstance(d.get('emojis'), dict) else {})
    if not novos:
        raise ErroBotPai('Nenhum emoji premium na mensagem.')
    usuario = str(d.get('usuario_id') or '').strip()
    with _lock:
        con = _con()
        try:
            row = con.execute('SELECT * FROM bots WHERE id=?', (str(d.get('bot_id')).strip().upper(),)).fetchone()
            config = json.loads(row['config_json'] or '{}')
            admins = [str(a) for a in config.get('admins') or []]
            if not usuario or (usuario != str(row['dono_id']) and usuario not in admins):
                raise ErroBotPai('Só o dono ou um admin da loja pode salvar emojis.', 403)
            config['boas_vindas_emojis'] = _emojis_premium({**(config.get('boas_vindas_emojis') or {}), **novos})
            config.setdefault('boas_vindas_ativo', False)  # garante que o gerenciador grave o mapa no filho
            con.execute('UPDATE bots SET config_json=?, config_versao=config_versao+1 WHERE id=?',
                        (json.dumps(config), row['id']))
            con.commit()
        finally:
            con.close()
    return {'ok': True, 'total': len(config['boas_vindas_emojis'])}


# ------------------------------------------------------------------ clientes do filho e comandos remotos
CLIENTES_POR_PAGINA = 50
CLIENTES_MAX = 5000
SNAPSHOT_VELHO_SEG = 60
SYNC_INTERVALO = 15
BROADCASTS_DIA = 20
MIDIAS_NA_FILA = 10        # imagens esperando o bot buscar, por bot
MIDIAS_POR_SYNC = 3        # imagens entregues por sincronização (resposta leve)
_RESUMO_CAMPOS = ('clientes', 'clientes_7d', 'saldo_total', 'vendas_qtd', 'vendas_valor', 'vendas_hoje_qtd',
                  'vendas_hoje_valor', 'vendas_7d_valor', 'banidos')
_TIPOS_COMANDO = ('mensagem', 'saldo', 'banir', 'desbanir', 'sincronizar', 'evento')
# Comando 'evento': o filho roda eventos_loja.acao(acao, dados) (Ano-Novo, caixa surpresa e SAC).
_EVENTO_ACOES = ('config', 'natal_anunciar', 'natal_responder', 'natal_remover', 'premio_salvar',
                 'premio_remover', 'caixa_enviar', 'sac_responder', 'sac_status',
                 'cupom_criar', 'cupom_desativar',   # cupons: coupons.py do filho
                 'promocoes_salvar',                 # promocoes_automaticas.py do filho
                 'preco_regra', 'preco_salvar')      # preços: central.ControleLogins do filho
_PROMOCOES_CAMPOS = ('ativo', 'texto', 'conteudo', 'intervalo_min_minutos', 'intervalo_max_minutos',
                     'limite_diario', 'intervalo_cliente_horas', 'hora_inicio', 'hora_fim')
_EVENTO_ENVIOS = ('natal_anunciar', 'caixa_enviar')   # um de cada por vez
EVENTO_DADOS_MAX = 120_000          # bytes do JSON de dados (prêmio "produto" leva uma linha por unidade)
EVENTOS_ENVIOS_DIA = 10             # anúncios de Ano-Novo + caixas em massa em 24 h (limite próprio)
EVENTOS_SNAPSHOT_MAX = 1_000_000    # retrato do eventos_loja.estado() guardado por bot
_TAGS_HTML = ('b', 'i', 'u', 's', 'code', 'pre', 'a', 'blockquote')


def _num(valor, inteiro=False):
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return 0
    if numero != numero or numero in (float('inf'), float('-inf')):
        return 0
    return int(numero) if inteiro else round(numero, 2)


def _texto_curto(valor, limite):
    return re.sub(r'[\x00-\x1f\x7f]', '', str(valor or '')).strip()[:limite]


def _limpar_resumo(resumo):
    if not isinstance(resumo, dict):
        return None
    return {k: _num(resumo.get(k), inteiro=k in ('clientes', 'clientes_7d', 'vendas_qtd', 'vendas_hoje_qtd', 'banidos'))
            for k in _RESUMO_CAMPOS}


def _limpar_cliente(c):
    if not isinstance(c, dict):
        return None
    uid = str(c.get('id') or '').strip()
    if not re.fullmatch(r'-?\d{1,20}', uid):
        return None
    ultima = c.get('ultima_compra')
    ultima = _num(ultima) if isinstance(ultima, (int, float)) and not isinstance(ultima, bool) and ultima > 0 else None
    return {'id': uid, 'nome': _texto_curto(c.get('nome'), 80), 'username': _texto_curto(c.get('username'), 40).lstrip('@'),
            'saldo': _num(c.get('saldo')), 'compras': max(0, _num(c.get('compras'), inteiro=True)),
            'gasto': max(0, _num(c.get('gasto'))), 'banido': bool(c.get('banido')), 'ultima_compra': ultima}


def _limpar_resultado(resultado):
    if not isinstance(resultado, dict):
        return {}
    limpo = {}
    for k, v in list(resultado.items())[:10]:
        k = _texto_curto(k, 30)
        if isinstance(v, bool) or v is None:
            limpo[k] = v
        elif isinstance(v, (int, float)):
            limpo[k] = _num(v) if isinstance(v, float) else int(v)
        else:
            limpo[k] = _texto_curto(v, 200)
    return limpo


class _SanitizadorHTML(HTMLParser):
    """Só as tags que o Telegram aceita; o resto vira texto escapado e tudo fecha certinho."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.saida, self.abertas = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in _TAGS_HTML or (tag == 'a' and 'a' in self.abertas):
            self.saida.append(escape(self.get_starttag_text() or '', quote=False))
            return
        if tag == 'a':
            href = str(dict(attrs).get('href') or '').strip()
            if not re.match(r'(https|tg)://', href, re.IGNORECASE):
                self.saida.append(escape(self.get_starttag_text() or '', quote=False))
                return
            self.saida.append(f'<a href="{escape(href, quote=True)}">')
        else:
            self.saida.append(f'<{tag}>')
        self.abertas.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.saida.append(escape(self.get_starttag_text() or '', quote=False))

    def handle_endtag(self, tag):
        if tag not in self.abertas:
            self.saida.append(escape(f'</{tag}>', quote=False))
            return
        while self.abertas:
            aberta = self.abertas.pop()
            self.saida.append(f'</{aberta}>')
            if aberta == tag:
                break

    def handle_data(self, data):
        self.saida.append(escape(data, quote=False))

    def resultado(self):
        self.close()
        return ''.join(self.saida) + ''.join(f'</{t}>' for t in reversed(self.abertas))


def sanitizar_html(texto):
    parser = _SanitizadorHTML()
    parser.feed(str(texto or ''))
    return parser.resultado()


def _brl(valor):
    return f'{abs(valor):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')


_PREMIO_NOMES = {'saldo': 'saldo', 'gift': 'gift card', 'cupom': 'cupom', 'desconto': 'desconto',
                 'produto': 'produto'}


def _premio_texto(p):
    if not isinstance(p, dict) or not p.get('tipo'):
        return ''
    tipo = str(p.get('tipo'))
    nome = _PREMIO_NOMES.get(tipo, tipo)
    try:
        valor = float(p.get('valor'))
    except (TypeError, ValueError):
        valor = None
    if tipo in ('saldo', 'gift') and valor:
        return f'{nome} R$ {_brl(valor)}'
    if tipo == 'desconto' and valor:
        return f'{nome} de {valor:g}%'
    titulo = _texto_curto(p.get('titulo'), 40)
    return f'{nome} "{titulo}"' if titulo else nome


def _resumo_evento(dados):
    acao, d = dados.get('acao'), dados.get('dados') or {}
    ref = f' #{_texto_curto(d.get("id"), 20)}' if d.get('id') not in (None, '') else ''
    if acao == 'config':
        partes = []
        for campo, nome in (('natal_ativo', 'Ano-Novo'), ('natal_botao_menu', 'botão de Ano-Novo no menu'),
                            ('sac_ativo', 'SAC')):
            if campo in d:
                partes.append(f'{nome} {"ligado" if d[campo] else "desligado"}')
        if 'natal_texto' in d or 'caixa_texto' in d:
            partes.append('textos atualizados')
        if 'sac_tempo_direto' in d or 'sac_tempo_ticket' in d:
            partes.append('tempos de resposta do SAC')
        return 'Eventos: ' + (', '.join(partes) if partes else 'configurações')
    if acao == 'natal_anunciar':
        return 'Ano-Novo: anúncio para todos os clientes'
    if acao == 'natal_responder':
        premio = _premio_texto(d.get('premio')) if d.get('decisao') == 'aprovar' else ''
        verbo = 'aprovar' if d.get('decisao') == 'aprovar' else 'recusar'
        return f'Ano-Novo: {verbo} pedido{ref}' + (f' com {premio}' if premio else '')
    if acao == 'natal_remover':
        return f'Ano-Novo: remover pedido{ref}'
    if acao == 'premio_salvar':
        premio = _premio_texto(d)
        return (f'Caixa surpresa: editar prêmio{ref}' if ref else 'Caixa surpresa: novo prêmio') + \
            (f' ({premio})' if premio else '')
    if acao == 'premio_remover':
        return f'Caixa surpresa: remover prêmio{ref}'
    if acao == 'caixa_enviar':
        alvo = d.get('alvo')
        if alvo == 'cliente':
            return f'Caixa surpresa para {_texto_curto(d.get("user_id"), 20)}'
        if alvo == 'aleatorio':
            return f'Caixa surpresa para {d.get("quantidade")} clientes aleatórios'
        return 'Caixa surpresa para todos os clientes'
    if acao == 'sac_responder':
        return f'SAC: responder{ref}'
    if acao == 'sac_status':
        return f'SAC: {"reabrir" if d.get("status") == "aberto" else "arquivar"}{ref}'
    if acao in ('cupom_criar', 'cupom_desativar'):
        return f'Cupom {_texto_curto(d.get("codigo"), 40)}: {"criar" if acao == "cupom_criar" else "desativar"}'
    if acao == 'promocoes_salvar':
        if set(d) == {'ativo'}:
            return f'Promoções automáticas {"ligadas" if d["ativo"] else "desligadas"}'
        return 'Promoções automáticas: salvar programação'
    if acao == 'preco_regra':
        valor = f'{d["valor"]:g}% sobre o custo' if d['modo'] == 'percentual' else f'R$ {_brl(d["valor"])} por produto'
        return f'Preços: regra geral de {valor}'
    if acao == 'preco_salvar':
        nome = _texto_curto(d.get('nome'), 60)
        if d['modo'] == 'regra':
            return f'Preço de {nome}: seguir a regra geral'
        return f'Preço de {nome}: ' + (f'{d["valor"]:g}% sobre o custo' if d['modo'] == 'percentual' else 'R$ ' + _brl(d['valor']))
    return 'Evento'


def _resumo_comando(tipo, dados):
    if tipo == 'evento':
        return _resumo_evento(dados)[:160]
    uid = dados.get('user_id', '')
    if tipo == 'mensagem':
        nome = 'Mensagem com imagem' if dados.get('imagem') else 'Mensagem'
        return f'{nome} para todos os clientes' if dados.get('alvo') == 'todos' else f'{nome} para {uid}'
    if tipo == 'saldo':
        return f'Saldo {"+" if dados["valor"] > 0 else "-"}R$ {_brl(dados["valor"])} para {uid}'
    if tipo == 'banir':
        return f'Banir {uid}'
    if tipo == 'desbanir':
        return f'Desbanir {uid}'
    return 'Sincronizar clientes'


def _user_id(valor):
    uid = str(valor or '').strip()
    if not re.fullmatch(r'\d{3,20}', uid):
        raise ErroBotPai('Informe o ID numérico do cliente.')
    return uid


def _validar_evento(d):
    """Checagem de forma; a validação completa (valores, textos, HTML) é do eventos_loja no filho."""
    acao = str(d.get('acao') or '').strip()
    if acao not in _EVENTO_ACOES:
        raise ErroBotPai('Ação de evento inválida.')
    dados = d.get('dados')
    if dados is None:
        dados = {}
    if not isinstance(dados, dict):
        raise ErroBotPai('Os dados da ação devem ser um objeto.')
    try:
        tamanho = len(json.dumps(dados, ensure_ascii=False).encode('utf-8'))
    except (TypeError, ValueError):
        raise ErroBotPai('Dados da ação inválidos.')
    if tamanho > EVENTO_DADOS_MAX:
        raise ErroBotPai(f'Dados grandes demais (máximo {EVENTO_DADOS_MAX // 1000} KB).', 413)
    if acao in ('natal_responder', 'natal_remover', 'premio_remover', 'sac_responder', 'sac_status'):
        if dados.get('id') in (None, '') or isinstance(dados.get('id'), (dict, list, bool)) \
                or len(str(dados['id'])) > 40:
            raise ErroBotPai('Informe o item da ação.')
    if acao == 'natal_responder' and dados.get('decisao') not in ('aprovar', 'recusar'):
        raise ErroBotPai('Escolha aprovar ou recusar o pedido.')
    if acao == 'sac_status' and dados.get('status') not in ('aberto', 'arquivado'):
        raise ErroBotPai('Status do SAC inválido.')
    if acao == 'sac_responder' and not 1 <= len(str(dados.get('mensagem') or '').strip()) <= 2000:
        raise ErroBotPai('A resposta deve ter entre 1 e 2000 caracteres.')
    if acao in ('cupom_criar', 'cupom_desativar'):
        codigo = str(dados.get('codigo') or '').strip().upper()
        if not re.fullmatch(r'[A-Z0-9_-]{3,40}', codigo):
            raise ErroBotPai('Código do cupom: de 3 a 40 letras, números, _ ou -.')
        dados['codigo'] = codigo
    if acao == 'cupom_criar':
        valor = _num(dados.get('valor'))
        if valor <= 0 or (dados.get('percentual') and valor > 100):
            raise ErroBotPai('Informe um desconto válido (percentual até 100%).')
        dados['valor'] = valor
    if acao == 'promocoes_salvar':
        dados = {k: dados[k] for k in _PROMOCOES_CAMPOS if k in dados}
        if not dados:
            raise ErroBotPai('Nada para salvar nas promoções.')
        if 'ativo' in dados and not isinstance(dados['ativo'], bool):
            raise ErroBotPai('Ligado/desligado inválido.')
        if 'texto' in dados and (not isinstance(dados['texto'], str) or not dados['texto'].strip()):
            raise ErroBotPai('Escreva pelo menos uma mensagem.')
        if 'conteudo' in dados and dados['conteudo'] not in ('mensagens', 'produtos'):
            raise ErroBotPai('Escolha enviar mensagens ou ofertas de produtos.')
        for campo in _PROMOCOES_CAMPOS[3:]:
            if campo in dados and (isinstance(dados[campo], bool) or not isinstance(dados[campo], (int, float))):
                raise ErroBotPai('Os intervalos e horários devem ser números inteiros.')
    if acao in ('preco_regra', 'preco_salvar'):
        modo = dados.get('modo')
        if modo not in (('percentual', 'acrescimo') if acao == 'preco_regra' else ('fixo', 'percentual', 'regra')):
            raise ErroBotPai('Tipo de preço inválido.')
        limpo = {'modo': modo}
        if modo != 'regra':
            try:
                limpo['valor'] = round(float(str(dados.get('valor')).replace(',', '.')), 2)
            except ValueError:
                raise ErroBotPai('Informe um valor válido.')
            if not 0 <= limpo['valor'] <= (10000 if modo == 'percentual' else 100000):
                raise ErroBotPai('Informe uma porcentagem de 0 a 10000% ou um valor de R$ 0 a R$ 100000.')
        if acao == 'preco_regra':
            limpo['substituir'] = dados.get('substituir') is True
        else:
            if not isinstance(dados.get('nome'), str) or not 1 <= len(dados['nome']) <= 300:
                raise ErroBotPai('Escolha o produto.')
            limpo['nome'] = dados['nome']
        dados = limpo
    if acao == 'caixa_enviar':
        alvo = dados.get('alvo')
        if alvo not in ('todos', 'aleatorio', 'cliente'):
            raise ErroBotPai('Escolha para quem enviar as caixas.')
        if alvo == 'cliente':
            dados['user_id'] = int(_user_id(dados.get('user_id')))
        if alvo == 'aleatorio':
            try:
                qtd = int(dados.get('quantidade'))
            except (TypeError, ValueError):
                qtd = 0
            if not 1 <= qtd <= 5000:
                raise ErroBotPai('A quantidade de clientes aleatórios deve ser de 1 a 5000.')
            dados['quantidade'] = qtd
    return {'acao': acao, 'dados': dados}


def _evento_em_massa(dados):
    return dados.get('acao') == 'natal_anunciar' or (
        dados.get('acao') == 'caixa_enviar' and (dados.get('dados') or {}).get('alvo') != 'cliente')


def _validar_comando(d):
    tipo = str(d.get('tipo') or '').strip()
    if tipo not in _TIPOS_COMANDO:
        raise ErroBotPai('Tipo de comando inválido.')
    if tipo == 'sincronizar':
        return tipo, {}
    if tipo == 'evento':
        return tipo, _validar_evento(d)
    if tipo == 'mensagem':
        alvo = str(d.get('alvo') or '').strip()
        if alvo not in ('todos', 'cliente'):
            raise ErroBotPai('Escolha enviar para todos ou para um cliente.')
        texto = str(d.get('texto') or '').strip()
        if len(texto) > 3500 or not (texto or d.get('imagem')):
            raise ErroBotPai('A mensagem deve ter entre 1 e 3500 caracteres.')
        dados = {'alvo': alvo, 'texto': sanitizar_html(texto)}
        if d.get('imagem'):
            dados['imagem'] = True   # o arquivo fica em filho_midias até o bot buscar
        if alvo == 'cliente':
            dados['user_id'] = _user_id(d.get('user_id'))
        botao_texto = re.sub(r'\s+', ' ', str(d.get('botao_texto') or '')).strip()
        botao_url = str(d.get('botao_url') or '').strip()
        if botao_texto or botao_url:
            if not 1 <= len(botao_texto) <= 40:
                raise ErroBotPai('O texto do botão deve ter entre 1 e 40 caracteres.')
            if (not re.match(r'(https|tg)://\S+$', botao_url, re.IGNORECASE) or len(botao_url) > 500):
                raise ErroBotPai('O link do botão deve começar com https:// ou tg://')
            dados.update(botao_texto=botao_texto, botao_url=botao_url)
        return tipo, dados
    dados = {'user_id': _user_id(d.get('user_id'))}
    if tipo == 'saldo':
        try:
            valor = round(float(str(d.get('valor')).replace(',', '.')), 2)
        except (TypeError, ValueError):
            raise ErroBotPai('Valor de saldo inválido.')
        if valor != valor or not 0 < abs(valor) <= 100000:
            raise ErroBotPai('O ajuste de saldo deve ser diferente de zero e no máximo R$ 100.000,00.')
        dados['valor'] = valor
    return tipo, dados


def _expirar_comandos(con, bot_id, agora):
    """Comandos sem resposta não travam o painel para sempre."""
    con.execute("UPDATE filho_comandos SET status='erro', feito_em=?, resultado_json=? "
                "WHERE bot_id=? AND status='pendente' AND criado_em<?",
                (agora, json.dumps({'erro': 'O bot não sincronizou a tempo.'}), bot_id, agora - 86400))
    con.execute("UPDATE filho_comandos SET status='erro', feito_em=?, resultado_json=? "
                "WHERE bot_id=? AND status='enviado' AND enviado_em<? AND (tipo!='mensagem' OR enviado_em<?)",
                (agora, json.dumps({'erro': 'O bot não respondeu.'}), bot_id, agora - 900, agora - 7200))
    con.execute("DELETE FROM filho_comandos WHERE bot_id=? AND (criado_em<? OR (tipo='sincronizar' "
                "AND dados_json LIKE '%\"auto\"%' AND status IN ('feito','erro') AND criado_em<?))",
                (bot_id, agora - 30 * 86400, agora - 3600))
    _limpar_midias(con)


def _limpar_midias(con):
    """A imagem só existe enquanto o comando espera o bot: entregue, vencido ou apagado, ela sai."""
    con.execute("DELETE FROM filho_midias WHERE comando_id NOT IN "
                "(SELECT id FROM filho_comandos WHERE status='pendente')")


def _enfileirar_sync(con, bot_id, auto):
    existe = con.execute("SELECT * FROM filho_comandos WHERE bot_id=? AND tipo='sincronizar' "
                         "AND status IN ('pendente','enviado') ORDER BY id DESC", (bot_id,)).fetchone()
    if existe:
        return existe['id']
    cur = con.execute('INSERT INTO filho_comandos (bot_id, tipo, dados_json, status, resumo, criado_em) '
                      'VALUES (?,?,?,?,?,?)', (bot_id, 'sincronizar', json.dumps({'auto': True} if auto else {}),
                                               'pendente', _resumo_comando('sincronizar', {}), time.time()))
    return cur.lastrowid


def _comando_publico(row, completo=False):
    item = {'id': row['id'], 'tipo': row['tipo'], 'status': row['status'], 'resumo': row['resumo'],
            'criado_em': row['criado_em']}
    if completo:
        try:
            item['resultado'] = json.loads(row['resultado_json']) if row['resultado_json'] else None
        except ValueError:
            item['resultado'] = None
        item['feito_em'] = row['feito_em']
    return item


def clientes(d, ip, usuario_id=None):
    busca = str(d.get('busca') or '').strip().lower()[:80]
    try:
        pagina = max(1, int(d.get('pagina') or 1))
    except (TypeError, ValueError):
        pagina = 1
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            agora = time.time()
            snap = con.execute('SELECT * FROM filho_snapshot WHERE bot_id=?', (row['id'],)).fetchone()
            atualizado = snap['atualizado_em'] if snap else None
            if (atualizado is None or agora - atualizado > SNAPSHOT_VELHO_SEG) and _status(row, agora) == 'ativo' \
                    and row['desejado'] == 'ligado':
                _enfileirar_sync(con, row['id'], auto=True)
                con.commit()
            online = esta_online(row, agora)
        finally:
            con.close()
    try:
        resumo = json.loads(snap['resumo_json']) if snap and snap['resumo_json'] else None
        lista = json.loads(snap['clientes_json']) if snap and snap['clientes_json'] else []
    except ValueError:
        resumo, lista = None, []
    if busca:
        lista = [c for c in lista if busca in c['id'].lower() or busca in c['nome'].lower()
                 or busca in c['username'].lower()]
    lista.sort(key=lambda c: c['gasto'], reverse=True)
    total = len(lista)
    paginas = max(1, -(-total // CLIENTES_POR_PAGINA))
    pagina = min(pagina, paginas)
    inicio = (pagina - 1) * CLIENTES_POR_PAGINA
    return {'atualizado_em': atualizado, 'online': online,
            'resumo': resumo or {k: 0 for k in _RESUMO_CAMPOS},
            'clientes': lista[inicio:inicio + CLIENTES_POR_PAGINA],
            'total': total, 'pagina': pagina, 'paginas': paginas}


def comando(d, ip, usuario_id=None):
    tipo, dados = _validar_comando(d)
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            _limitar(f'comando:{row["id"]}', 60, 600)
            if _status(row) != 'ativo':
                raise ErroBotPai('A licença deste bot venceu. Renove com uma key nova.', 402)
            agora = time.time()
            _expirar_comandos(con, row['id'], agora)
            if tipo == 'sincronizar':
                cid = _enfileirar_sync(con, row['id'], auto=False)
                con.commit()
                return {'ok': True, 'comando': _comando_publico(
                    con.execute('SELECT * FROM filho_comandos WHERE id=?', (cid,)).fetchone())}
            abertos = con.execute("SELECT tipo, dados_json FROM filho_comandos WHERE bot_id=? "
                                  "AND status IN ('pendente','enviado')", (row['id'],)).fetchall()
            if len(abertos) >= 50:
                raise ErroBotPai('Muitos comandos aguardando o bot. Aguarde alguns minutos.', 429)
            if tipo == 'mensagem' and dados['alvo'] == 'todos':
                if any(a['tipo'] == 'mensagem' and json.loads(a['dados_json']).get('alvo') == 'todos' for a in abertos):
                    raise ErroBotPai('Já existe um envio em andamento.', 409)
                feitos = sum(1 for r in con.execute("SELECT dados_json FROM filho_comandos WHERE bot_id=? AND "
                                                    "tipo='mensagem' AND criado_em>?", (row['id'], agora - 86400))
                             if json.loads(r['dados_json']).get('alvo') == 'todos')
                if feitos >= BROADCASTS_DIA:
                    raise ErroBotPai(f'Limite de {BROADCASTS_DIA} envios para todos em 24 horas atingido.', 429)
            if tipo == 'evento' and dados['acao'] in _EVENTO_ENVIOS:
                if any(a['tipo'] == 'evento' and json.loads(a['dados_json']).get('acao') == dados['acao']
                       for a in abertos):
                    raise ErroBotPai('Já existe um envio deste tipo aguardando o bot.', 409)
                if _evento_em_massa(dados):
                    feitos = sum(1 for r in con.execute("SELECT dados_json FROM filho_comandos WHERE bot_id=? AND "
                                                        "tipo='evento' AND criado_em>?", (row['id'], agora - 86400))
                                 if _evento_em_massa(json.loads(r['dados_json'])))
                    if feitos >= EVENTOS_ENVIOS_DIA:
                        raise ErroBotPai(f'Limite de {EVENTOS_ENVIOS_DIA} anúncios e caixas em massa em 24 horas '
                                         'atingido.', 429)
            imagem = None
            if dados.get('imagem') and tipo == 'mensagem':
                import envio_imagem
                aguardando = con.execute('SELECT COUNT(*) FROM filho_midias WHERE bot_id=?', (row['id'],)).fetchone()[0]
                if aguardando >= MIDIAS_NA_FILA:
                    raise ErroBotPai('Muitas imagens aguardando o bot. Espere ele sincronizar.', 429)
                try:
                    imagem = envio_imagem.ler_dataurl(d.get('imagem'))
                except envio_imagem.ErroImagem as erro:
                    raise ErroBotPai(str(erro))
            cur = con.execute('INSERT INTO filho_comandos (bot_id, tipo, dados_json, status, resumo, criado_em) '
                              'VALUES (?,?,?,?,?,?)', (row['id'], tipo, json.dumps(dados, ensure_ascii=False),
                                                       'pendente', _resumo_comando(tipo, dados), agora))
            if imagem:
                con.execute('INSERT INTO filho_midias (comando_id, bot_id, imagem) VALUES (?,?,?)',
                            (cur.lastrowid, row['id'], imagem))
            con.commit()
            return {'ok': True, 'comando': _comando_publico(
                con.execute('SELECT * FROM filho_comandos WHERE id=?', (cur.lastrowid,)).fetchone())}
        finally:
            con.close()


def comandos(d, ip, usuario_id=None):
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            _expirar_comandos(con, row['id'], time.time())
            con.commit()
            linhas = con.execute("SELECT * FROM filho_comandos WHERE bot_id=? AND NOT (tipo='sincronizar' AND "
                                 "dados_json LIKE '%\"auto\"%') ORDER BY id DESC LIMIT 30", (row['id'],)).fetchall()
            return {'comandos': [_comando_publico(r, completo=True) for r in linhas]}
        finally:
            con.close()


def eventos(d, ip, usuario_id=None):
    """Painel: retrato do Ano-Novo / caixa surpresa / SAC enviado pelo filho + os últimos comandos 'evento'."""
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            agora = time.time()
            _expirar_comandos(con, row['id'], agora)
            con.commit()
            snap = con.execute('SELECT * FROM filho_eventos WHERE bot_id=?', (row['id'],)).fetchone()
            linhas = con.execute("SELECT * FROM filho_comandos WHERE bot_id=? AND tipo='evento' "
                                 "ORDER BY id DESC LIMIT 20", (row['id'],)).fetchall()
            online = esta_online(row, agora)
        finally:
            con.close()
    try:
        retrato = json.loads(snap['eventos_json']) if snap else None
    except ValueError:
        retrato = None
    return {'eventos': retrato, 'atualizado_em': snap['atualizado_em'] if snap and retrato is not None else None,
            'online': online, 'comandos': [_comando_publico(r, completo=True) for r in linhas]}


def _eventos_json(eventos):
    """Retrato do eventos_loja.estado(): objeto JSON de até EVENTOS_SNAPSHOT_MAX bytes, senão é ignorado."""
    if not isinstance(eventos, dict):
        return None
    try:
        texto = json.dumps(eventos, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None
    return texto if len(texto.encode('utf-8')) <= EVENTOS_SNAPSHOT_MAX else None


LOJA_VALIDA_SEGUNDOS = 120   # sem filho-sync nesse tempo, a loja web do filho fica indisponível


def _loja_porta_valida(valor):
    if isinstance(valor, bool):
        return None
    try:
        porta = int(valor)
    except (TypeError, ValueError):
        return None
    return porta if 1024 <= porta <= 65535 and str(valor).strip() == str(porta) else None


def loja_porta(bot_id):
    """Porta local da loja web do filho, ou None se o bot não existe, não está ativo/ligado ou sumiu."""
    bot_id = str(bot_id or '').strip().upper()
    if not re.fullmatch(r'BF-[A-F0-9]{8}', bot_id):
        return None
    with _lock:
        con = _con()
        try:
            row = con.execute('SELECT * FROM bots WHERE id=?', (bot_id,)).fetchone()
        finally:
            con.close()
    if row is None or _status(row) != 'ativo' or row['desejado'] != 'ligado':
        return None
    porta = row['loja_porta'] or 0
    if not porta or not 0 <= time.time() - (row['loja_visto_em'] or 0) < LOJA_VALIDA_SEGUNDOS:
        return None
    return int(porta)


def filho_sync(d):
    """O bot filho manda o retrato dos clientes e os resultados; recebe os comandos pendentes."""
    if not isinstance(d, dict):
        raise ErroBotPai('Envie um objeto JSON.')
    bot_id = str(d.get('bot_id') or '').strip().upper()
    _limitar(f'filho_sync:{bot_id[:20]}', 30, 60)
    if not licenca(d).get('valido'):
        raise ErroBotPai('Bot sem licença ativa.', 403)
    resumo = _limpar_resumo(d.get('resumo')) if 'resumo' in d else None
    lista = None
    if isinstance(d.get('clientes'), list):
        lista = [c for c in (_limpar_cliente(x) for x in d['clientes'][:CLIENTES_MAX]) if c]
    resultados = d.get('resultados') if isinstance(d.get('resultados'), list) else []
    eventos_json = _eventos_json(d.get('eventos')) if 'eventos' in d else None
    loja = _loja_porta_valida(d.get('loja_porta')) if 'loja_porta' in d else None
    agora = time.time()
    with _lock:
        con = _con()
        try:
            if 'loja_porta' in d:
                con.execute('UPDATE bots SET loja_porta=?, loja_visto_em=? WHERE id=?',
                            (loja or 0, agora if loja else 0, bot_id))
            if eventos_json is not None:
                con.execute('INSERT INTO filho_eventos (bot_id, atualizado_em, eventos_json) VALUES (?,?,?) '
                            'ON CONFLICT(bot_id) DO UPDATE SET atualizado_em=excluded.atualizado_em, '
                            'eventos_json=excluded.eventos_json', (bot_id, agora, eventos_json))
            if resumo is not None or lista is not None:
                atual = con.execute('SELECT * FROM filho_snapshot WHERE bot_id=?', (bot_id,)).fetchone()
                resumo_json = json.dumps(resumo) if resumo is not None else (atual['resumo_json'] if atual else None)
                clientes_json = (json.dumps(lista, ensure_ascii=False) if lista is not None
                                 else (atual['clientes_json'] if atual else None))
                con.execute('INSERT INTO filho_snapshot (bot_id, atualizado_em, resumo_json, clientes_json) '
                            'VALUES (?,?,?,?) ON CONFLICT(bot_id) DO UPDATE SET atualizado_em=excluded.atualizado_em, '
                            'resumo_json=excluded.resumo_json, clientes_json=excluded.clientes_json',
                            (bot_id, agora, resumo_json, clientes_json))
                if lista is not None:  # retrato novo atende os pedidos de sincronizar em aberto
                    con.execute("UPDATE filho_comandos SET status='feito', feito_em=? WHERE bot_id=? "
                                "AND tipo='sincronizar' AND status IN ('pendente','enviado')", (agora, bot_id))
            for r in resultados[:100]:
                if not isinstance(r, dict) or r.get('status') not in ('feito', 'erro'):
                    continue
                try:
                    cid = int(r.get('id'))
                except (TypeError, ValueError):
                    continue
                con.execute("UPDATE filho_comandos SET status=?, resultado_json=?, feito_em=? WHERE id=? "
                            "AND bot_id=? AND status IN ('pendente','enviado')",
                            (r['status'], json.dumps(_limpar_resultado(r.get('resultado'))), agora, cid, bot_id))
            _expirar_comandos(con, bot_id, agora)
            pendentes = con.execute("SELECT * FROM filho_comandos WHERE bot_id=? AND status='pendente' "
                                    "ORDER BY id LIMIT 20", (bot_id,)).fetchall()
            entregar, midias = [], 0
            for p in pendentes:
                dados = json.loads(p['dados_json'] or '{}')
                if p['tipo'] == 'mensagem' and dados.get('imagem'):
                    if midias >= MIDIAS_POR_SYNC:
                        break   # mantém a ordem: o resto vai na próxima sincronização
                    midias += 1
                    midia = con.execute('SELECT imagem FROM filho_midias WHERE comando_id=?', (p['id'],)).fetchone()
                    dados['imagem'] = base64.b64encode(midia['imagem']).decode('ascii') if midia else ''
                entregar.append({'id': p['id'], 'tipo': p['tipo'], 'dados': dados})
                con.execute("UPDATE filho_comandos SET status='enviado', enviado_em=? WHERE id=?", (agora, p['id']))
            _limpar_midias(con)
            con.commit()
        finally:
            con.close()
    return {'ok': True, 'intervalo': SYNC_INTERVALO,
            'comandos': entregar}


# ------------------------------------------------------------------ equipe do painel do bot filho
# O dono do filho cadastra pessoas (ex.: suporte) pelo ID do Telegram e escolhe as abas do painel /botpai
# que cada uma abre. A pessoa entra com um código mandado PELO BOT DO FILHO e recebe uma sessão própria
# (guardada só como hash), presa ao par (bot_id, user_id). A permissão é lida a cada pedido: remover
# ou desmarcar vale na hora.
EQUIPE_SESSAO_SEG = 7 * 86400
EQUIPE_SESSOES_POR_MEMBRO = 10
_codigos_equipe = {}   # (bot_id, user_id) -> {'h': hash, 'exp': ts, 'tent': n}
_CAMPOS_AUTH = ('bot_id', 'chave', 'equipe_sessao', 'initData', 'sessao')
_NEGADO_EQUIPE = 'Sua conta da equipe não tem permissão para isso. Peça ao dono do bot.'

# Mapa explícito rota/ação -> permissão. Fora daqui, membro da equipe recebe 403.
_COMANDO_PERM = {'mensagem': ('messages',), 'saldo': ('clients',), 'banir': ('clients',),
                 'desbanir': ('clients',), 'sincronizar': ('clients', 'overview')}
_EVENTO_PERM = {'natal_anunciar': 'natal', 'natal_responder': 'natal', 'natal_remover': 'natal',
                'premio_salvar': 'natal', 'premio_remover': 'natal', 'caixa_enviar': 'natal',
                'cupom_criar': 'natal', 'cupom_desativar': 'natal',   # o card de cupons fica na aba Ano-Novo
                'sac_responder': 'sac', 'sac_status': 'sac', 'promocoes_salvar': 'promo',
                'preco_regra': 'store', 'preco_salvar': 'store'}
_EVENTO_CONFIG_PERM = {'natal_ativo': 'natal', 'natal_botao_menu': 'natal', 'natal_texto': 'natal',
                       'caixa_texto': 'natal', 'sac_ativo': 'sac',
                       'sac_tempo_direto': 'sac', 'sac_tempo_ticket': 'sac'}
_EDITAR_TOPO_PERM = {'nome_loja': 'store'}   # token, dono_id, hospedagem e estoque_modo: só o dono
_EDITAR_CONFIG_PERM = {'suporte': 'store', 'imagem_url': 'store', 'markup_percentual': 'store',
                       'boas_vindas_ativo': 'welcome', 'boas_vindas_texto': 'welcome',
                       'boas_vindas_foto': 'welcome', 'boas_vindas_emojis': 'welcome',
                       'entrada_obrigatoria': 'accesstab', 'entrada_destino': 'accesstab',
                       'entrada_link': 'accesstab', 'entrada_id': 'accesstab', 'entrada_bot': 'accesstab'}
# Retrato dos eventos: parte -> permissão que enxerga.
_EVENTOS_PARTES = {'natal': 'natal', 'caixa': 'natal', 'cupons': 'natal', 'sac': 'sac', 'promocoes': 'promo',
                   'precos': 'store'}
_INFO_MEMBRO = ('id', 'nome_loja', 'username', 'estoque_modo', 'status', 'desejado', 'online', 'processo_ativo',
                'estado_processo', 'erro', 'expira_em', 'expira_texto', 'dias_restantes', 'apagar_em_texto',
                'criado_texto', 'criado_em', 'servidor_em', 'suporte_url', 'foto_url')


def _eq():
    import equipe_filho
    return equipe_filho


def _bot_id_valido(valor):
    bot_id = str(valor or '').strip().upper()
    if not re.fullmatch(r'BF-[A-F0-9]{8}', bot_id):
        raise ErroBotPai('Informe o ID do bot (ex.: BF-1A2B3C4D).')
    return bot_id


def _uid_equipe(valor):
    uid = str(valor or '').strip()
    if not uid.isdigit() or not 0 < int(uid) < 10 ** 13:
        raise ErroBotPai('Informe o ID numérico do Telegram.')
    return str(int(uid))


def _item_membro(r):
    try:
        perms = [p for p in json.loads(r['permissoes_json'] or '[]') if p in _eq().CHAVES]
    except ValueError:
        perms = []
    return {'id': int(r['user_id']), 'nome': r['nome'] or '', 'permissoes': [k for k in _eq().CHAVES if k in perms],
            'criado_em': _data(r['criado_em']), 'atualizado_em': _data(r['atualizado_em'])}


def _listar_equipe(con, bot_id):
    linhas = con.execute('SELECT * FROM filho_equipe WHERE bot_id=?', (bot_id,)).fetchall()
    return sorted((_item_membro(r) for r in linhas), key=lambda m: (m['nome'].lower(), m['id']))


def _salvar_membro(con, row, user_id, nome=None, permissoes=None):
    """Cadastra/atualiza (nome=None ou permissoes=None mantém o atual). Devolve (membro, é_novo)."""
    uid = _uid_equipe(user_id)
    if uid == str(row['dono_id']):
        raise ErroBotPai('Esse ID é o dono do bot (já tem acesso completo).')
    atual = con.execute('SELECT * FROM filho_equipe WHERE bot_id=? AND user_id=?', (row['id'], uid)).fetchone()
    if atual is None:
        total = con.execute('SELECT COUNT(*) FROM filho_equipe WHERE bot_id=?', (row['id'],)).fetchone()[0]
        if total >= _eq().LIMITE_MEMBROS:
            raise ErroBotPai(f'No máximo {_eq().LIMITE_MEMBROS} pessoas na equipe.')
    try:
        perms = _eq().limpar_perms(permissoes if permissoes is not None else
                                   (json.loads(atual['permissoes_json'] or '[]') if atual else []))
    except _eq().ErroEquipe as erro:
        raise ErroBotPai(erro.msg, erro.status)
    except ValueError:
        perms = []
    nome = re.sub(r'\s+', ' ', str(nome)).strip()[:60] if nome is not None else (atual['nome'] if atual else '')
    agora = time.time()
    con.execute('INSERT INTO filho_equipe (bot_id, user_id, nome, permissoes_json, criado_em, atualizado_em) '
                'VALUES (?,?,?,?,?,?) ON CONFLICT(bot_id, user_id) DO UPDATE SET nome=excluded.nome, '
                'permissoes_json=excluded.permissoes_json, atualizado_em=excluded.atualizado_em',
                (row['id'], uid, nome or '', json.dumps(perms), agora, agora))
    novo = con.execute('SELECT * FROM filho_equipe WHERE bot_id=? AND user_id=?', (row['id'], uid)).fetchone()
    return _item_membro(novo), atual is None


def _remover_membro(con, bot_id, user_id):
    uid = _uid_equipe(user_id)
    cur = con.execute('DELETE FROM filho_equipe WHERE bot_id=? AND user_id=?', (bot_id, uid))
    con.execute('DELETE FROM filho_equipe_sessoes WHERE bot_id=? AND user_id=?', (bot_id, uid))
    _codigos_equipe.pop((bot_id, uid), None)
    return cur.rowcount > 0


def _link_equipe(url_site, bot_id):
    return f'{(url_site or "").rstrip("/")}/botpai#id={bot_id}&equipe=1'


def _avisar_novo_membro(row, membro, url_site):
    _avisar(row['token'], membro['id'],
            f'🧑‍💼 Você foi adicionado à <b>equipe do painel</b> do bot <b>{escape(row["nome_loja"])}</b>.\n\n'
            f'Para entrar: abra {_link_equipe(url_site, row["id"])}, toque em <b>Entrar como equipe</b>, '
            'informe seu ID do Telegram e digite o código que este bot vai mandar aqui.\n\n'
            'Você só vê as áreas que o dono liberou.')


def _permissoes_publicas():
    return [{'chave': k, 'rotulo': r, 'descricao': desc, 'sensivel': desc.startswith('⚠️')}
            for k, r, desc in _eq().PERMISSOES]


def _executar_op_equipe(con, row, d):
    """op listar/salvar/remover. Devolve (resposta, membro_novo_ou_None)."""
    op = str(d.get('op') or 'listar')
    resposta, novo = {}, None
    if op == 'salvar':
        permissoes = d.get('permissoes') if 'permissoes' in d else None
        membro, eh_novo = _salvar_membro(con, row, d.get('user_id'), d.get('nome') if 'nome' in d else None,
                                         permissoes)
        con.commit()
        resposta['membro'] = membro
        novo = membro if eh_novo else None
    elif op == 'remover':
        resposta['removido'] = _remover_membro(con, row['id'], d.get('user_id'))
        con.commit()
    elif op != 'listar':
        raise ErroBotPai('Operação inválida.')
    resposta.update(ok=True, membros=_listar_equipe(con, row['id']))
    return resposta, novo


def equipe_painel(d, ip, usuario_id=None, url_site=''):
    """Aba Equipe e canais do painel: só o dono (chave do link ou sessão da loja do dono verificado)."""
    with _lock:
        con = _con()
        try:
            row = _bot_autenticado(con, d, ip, usuario_id=usuario_id)
            resposta, novo = _executar_op_equipe(con, row, d)
        finally:
            con.close()
    if novo:
        _avisar_novo_membro(row, novo, url_site)
    resposta.update(permissoes=_permissoes_publicas(), limite=_eq().LIMITE_MEMBROS,
                    link=_link_equipe(url_site, row['id']), nunca=_eq().NUNCA_TEXTO)
    return resposta


def equipe_filho_api(d, url_site=''):
    """Menu "Equipe do Painel Web" do /admin do bot filho. Autentica pela licença (segredo do filho) e só
    o dono ou um admin completo da loja (config do Bot Pai) mexe."""
    if not isinstance(d, dict):
        raise ErroBotPai('Envie um objeto JSON.')
    if not licenca(d).get('valido'):
        raise ErroBotPai('Bot sem licença ativa.', 403)
    usuario = str(d.get('usuario_id') or '').strip()
    with _lock:
        con = _con()
        try:
            row = con.execute('SELECT * FROM bots WHERE id=?', (str(d.get('bot_id')).strip().upper(),)).fetchone()
            admins = [str(a) for a in json.loads(row['config_json'] or '{}').get('admins') or []]
            if not usuario or (usuario != str(row['dono_id']) and usuario not in admins):
                raise ErroBotPai('Só o dono ou um admin completo da loja mexe na equipe.', 403)
            resposta, novo = _executar_op_equipe(con, row, d)
        finally:
            con.close()
    if novo:
        _avisar_novo_membro(row, novo, url_site)
    resposta['link'] = _link_equipe(url_site, row['id'])
    return resposta


def _resolver_membro(con, bot_id, texto):
    """ID numérico ou @usuário (procurado nos clientes do filho) -> linha da equipe, ou None."""
    t = str(texto or '').strip().lstrip('@')
    if not t or len(t) > 40:
        raise ErroBotPai('Informe seu ID numérico ou @usuário do Telegram.')
    uid = None
    if t.isdigit():
        uid = str(int(t))
    else:
        snap = con.execute('SELECT clientes_json FROM filho_snapshot WHERE bot_id=?', (bot_id,)).fetchone()
        try:
            lista = json.loads(snap['clientes_json']) if snap and snap['clientes_json'] else []
        except ValueError:
            lista = []
        uid = next((str(c.get('id')) for c in lista if isinstance(c, dict)
                    and str(c.get('username') or '').lower() == t.lower()), None)
    if not uid:
        return None
    return con.execute('SELECT * FROM filho_equipe WHERE bot_id=? AND user_id=?', (bot_id, uid)).fetchone()


def equipe_codigo(d, ip):
    """Login da equipe: manda um código de 6 dígitos pelo bot do filho. Mesma resposta para quem não é membro."""
    _limitar(f'equipe_codigo:{ip}', 8, 3600)
    bot_id = _bot_id_valido(d.get('bot_id'))
    con = _con()
    try:
        row = con.execute('SELECT * FROM bots WHERE id=?', (bot_id,)).fetchone()
        membro = _resolver_membro(con, bot_id, d.get('usuario')) if row and not row['apagado_em'] else None
    finally:
        con.close()
    if membro is None:
        return {'ok': True}   # não revela quem é da equipe
    chave, agora = (bot_id, membro['user_id']), time.time()
    codigo = f'{secrets.randbelow(10 ** 6):06d}'
    with _lock:
        atual = _codigos_equipe.get(chave)
        if atual and atual['exp'] - 540 > agora:   # no máx. 1 código por minuto
            raise ErroBotPai('Código já enviado. Veja o chat do bot e aguarde 1 minuto para pedir outro.', 429)
        _codigos_equipe[chave] = {'h': _sha(f'{bot_id}:{membro["user_id"]}:{codigo}'), 'exp': agora + 600, 'tent': 0}
    texto = (f'🔐 <b>Código de acesso ao painel da equipe</b> do bot <b>{escape(row["nome_loja"])}</b>\n\n'
             f'<code>{codigo}</code>\n\nVálido por 10 minutos. Se não foi você, ignore esta mensagem e '
             '<b>não compartilhe</b> o código com ninguém.')
    if not _enviar_telegram(row['token'], int(membro['user_id']), texto):
        with _lock:
            _codigos_equipe.pop(chave, None)
        raise ErroBotPai(f'Não conseguimos falar com você pelo bot @{row["username"]}. Abra esse bot no Telegram, '
                         'envie /start e tente de novo.', 400)
    return {'ok': True}


def equipe_entrar(d, ip):
    _limitar(f'equipe_entrar:{ip}', 30, 600)
    bot_id = _bot_id_valido(d.get('bot_id'))
    codigo = re.sub(r'\D', '', str(d.get('codigo') or ''))
    with _lock:
        con = _con()
        try:
            membro = _resolver_membro(con, bot_id, d.get('usuario'))
            chave = (bot_id, membro['user_id']) if membro else None
            pedido = _codigos_equipe.get(chave) if chave else None
            if not pedido or pedido['exp'] < time.time():
                raise ErroBotPai('Código expirado. Peça um novo.', 400)
            pedido['tent'] += 1
            if pedido['tent'] > 5:
                _codigos_equipe.pop(chave, None)
                raise ErroBotPai('Muitas tentativas erradas. Peça um novo código.', 429)
            if len(codigo) != 6 or not _iguais(pedido['h'], _sha(f'{bot_id}:{membro["user_id"]}:{codigo}')):
                raise ErroBotPai('Código incorreto.', 400)
            _codigos_equipe.pop(chave, None)
            token, agora = secrets.token_urlsafe(32), time.time()
            con.execute('DELETE FROM filho_equipe_sessoes WHERE expira_em<?', (agora,))
            con.execute('INSERT INTO filho_equipe_sessoes (hash, bot_id, user_id, criado_em, expira_em) '
                        'VALUES (?,?,?,?,?)', (_sha(token), bot_id, membro['user_id'], agora, agora + EQUIPE_SESSAO_SEG))
            con.execute('DELETE FROM filho_equipe_sessoes WHERE bot_id=? AND user_id=? AND hash NOT IN ('
                        'SELECT hash FROM filho_equipe_sessoes WHERE bot_id=? AND user_id=? '
                        'ORDER BY criado_em DESC LIMIT ?)',
                        (bot_id, membro['user_id'], bot_id, membro['user_id'], EQUIPE_SESSOES_POR_MEMBRO))
            con.commit()
            item = _item_membro(membro)
        finally:
            con.close()
    return {'ok': True, 'bot_id': bot_id, 'equipe_sessao': token, 'nome': item['nome'],
            'permissoes': item['permissoes'], 'expira_em': agora + EQUIPE_SESSAO_SEG}


def equipe_sair(d, ip):
    token = str(d.get('equipe_sessao') or '')
    if token:
        with _lock:
            con = _con()
            try:
                con.execute('DELETE FROM filho_equipe_sessoes WHERE hash=?', (_sha(token),))
                con.commit()
            finally:
                con.close()
    return {'ok': True}


def _membro_da_sessao(con, d, ip):
    bot_id = str(d.get('bot_id') or '').strip().upper()
    token = str(d.get('equipe_sessao') or '')
    r = None
    if len(token) >= 20:
        r = con.execute('SELECT e.* FROM filho_equipe_sessoes s JOIN filho_equipe e ON e.bot_id=s.bot_id '
                        'AND e.user_id=s.user_id JOIN bots b ON b.id=s.bot_id WHERE s.hash=? AND s.bot_id=? '
                        'AND s.expira_em>? AND b.apagado_em IS NULL', (_sha(token), bot_id, time.time())).fetchone()
    if r is None:
        _limitar(f'painel_erro:{ip}', 15, 600)
        raise ErroBotPai('Sua sessão da equipe expirou ou você não está mais na equipe. Entre de novo.', 401)
    item = _item_membro(r)
    return {'bot_id': bot_id, 'user_id': item['id'], 'nome': item['nome'], 'permissoes': set(item['permissoes'])}


def _permitido_membro(rota, d, perms):
    """Default negar: só o que está mapeado aqui passa para membro da equipe."""
    if rota == 'painel':
        return True   # a resposta é recortada em _info_membro
    if rota == 'clientes':
        return 'clients' in perms
    if rota == 'comandos':
        return bool(perms & {'clients', 'messages'})
    if rota == 'eventos':
        return bool(perms & {'natal', 'sac', 'promo', 'store'})
    if rota == 'comando':
        tipo = d.get('tipo')
        if tipo == 'evento':
            acao = d.get('acao')
            if acao == 'config':
                dados = d.get('dados')
                return (isinstance(dados, dict) and bool(dados)
                        and all(_EVENTO_CONFIG_PERM.get(k) in perms for k in dados))
            return isinstance(acao, str) and _EVENTO_PERM.get(acao) in perms
        precisa = _COMANDO_PERM.get(tipo) if isinstance(tipo, str) else None
        return bool(precisa) and any(p in perms for p in precisa)
    if rota == 'editar':
        extras = [k for k in d if k not in _CAMPOS_AUTH]
        if not extras:
            return False
        for k in extras:
            if k == 'config':
                config = d['config']
                if not isinstance(config, dict) or not config:
                    return False
                if not all(_EDITAR_CONFIG_PERM.get(c) in perms for c in config):
                    return False
            elif _EDITAR_TOPO_PERM.get(k) not in perms:
                return False
        return True
    return False


def _info_membro(info, membro):
    perms = membro['permissoes']
    out = {k: info.get(k) for k in _INFO_MEMBRO}
    out['dono_id'] = ''
    out['dono_verificado'] = True   # o card de vincular o dono é só do dono
    out['hospedagem'] = 'gerenciada'
    out['clientes_resumo'] = info.get('clientes_resumo') if perms & {'overview', 'clients'} else None
    config = info.get('config') or {}
    visivel = {k: v for k, v in config.items() if _EDITAR_CONFIG_PERM.get(k) in perms}
    if perms & {'welcome', 'accesstab'} and 'canal_vendas' in config:
        visivel['canal_vendas'] = config['canal_vendas']
    out['config'] = visivel
    out.update(gateways=[], pagador=None, pagador_padrao=False, credenciais_configuradas={},
               papel='equipe', equipe={'user_id': membro['user_id'], 'nome': membro['nome'],
                                       'permissoes': [k for k in _eq().CHAVES if k in perms]})
    return out


def _acoes_evento(ids):
    if not ids:
        return {}
    con = _con()
    try:
        marcas = ','.join('?' * len(ids))
        return {r['id']: (json.loads(r['dados_json'] or '{}') or {}).get('acao')
                for r in con.execute(f'SELECT id, dados_json FROM filho_comandos WHERE id IN ({marcas})', list(ids))}
    finally:
        con.close()


def _evento_visivel(acao, perms):
    return acao == 'config' or _EVENTO_PERM.get(acao) in perms


def _filtrar_para_membro(rota, resposta, membro):
    perms = membro['permissoes']
    if rota in ('painel', 'editar'):
        return _info_membro(resposta, membro)
    if rota == 'comandos':
        resposta['comandos'] = [c for c in resposta.get('comandos') or []
                                if c['tipo'] != 'evento' and any(p in perms for p in _COMANDO_PERM.get(c['tipo'], ()))]
    if rota == 'eventos':
        retrato = resposta.get('eventos')
        if isinstance(retrato, dict):
            resposta['eventos'] = {k: v for k, v in retrato.items()
                                   if k == 'config' or _EVENTOS_PARTES.get(k) in perms}
            if isinstance(resposta['eventos'].get('precos'), dict):
                resposta['eventos']['precos'].pop('saldos', None)   # saldo nos fornecedores: só o dono vê
        acoes = _acoes_evento([c['id'] for c in resposta.get('comandos') or []])
        resposta['comandos'] = [c for c in resposta.get('comandos') or [] if _evento_visivel(acoes.get(c['id']), perms)]
    return resposta


def _tratar_membro(rota, d, ip, painel_rotas):
    con = _con()
    try:
        membro = _membro_da_sessao(con, d, ip)
    finally:
        con.close()
    funcao = painel_rotas.get(rota)
    if funcao is None or not _permitido_membro(rota, d, membro['permissoes']):
        raise ErroBotPai(_NEGADO_EQUIPE, 403)
    if rota == 'comando' and d.get('tipo') in ('saldo', 'banir', 'desbanir') \
            and str(d.get('user_id') or '').strip() == str(membro['user_id']):
        raise ErroBotPai('Membros da equipe não podem alterar a própria conta. Peça ao dono do bot.', 403)
    d = {k: v for k, v in d.items() if k != 'chave'}
    marca = _membro_ctx.set(membro)
    try:
        resposta = funcao(d, ip, usuario_id=None)
    finally:
        _membro_ctx.reset(marca)
    return _filtrar_para_membro(rota, resposta, membro)


def tratar(rota, d, ip, url_site, usuario_id=None):
    """Ponto de entrada das rotas /api/botpai/* (chamado pelo webapp.py).

    usuario_id = conta logada na loja principal (initData/sessão), ou None. As rotas do painel
    aceitam a chave do link OU essa sessão quando ela é do dono já verificado do bot."""
    acao_rota = rota.rsplit('/', 1)[-1]
    equipe_login = {'equipe-codigo': equipe_codigo, 'equipe-entrar': equipe_entrar, 'equipe-sair': equipe_sair}
    if acao_rota in equipe_login:
        return equipe_login[acao_rota](d, ip)
    if acao_rota == 'equipe-filho':
        _limitar(f'equipe_filho:{ip}:{str(d.get("bot_id"))[:20]}', 30, 60)
        return equipe_filho_api(d, url_site)
    painel_rotas = {'vincular-codigo': vincular_codigo, 'vincular-confirmar': vincular_confirmar,
                    'painel': painel, 'acao': acao, 'editar': editar, 'renovar': renovar,
                    'estoque-testar': estoque_testar,
                    'clientes': clientes, 'comando': comando, 'comandos': comandos, 'eventos': eventos}
    if 'equipe_sessao' in d:
        # Membro da equipe do filho: só as rotas/ações mapeadas para as permissões dele.
        return _tratar_membro(acao_rota, d, ip, painel_rotas)
    if acao_rota == 'equipe':
        return equipe_painel(d, ip, usuario_id, url_site)
    if acao_rota == 'resgatar':
        return resgatar(d, ip, url_site, usuario_id)
    if acao_rota == 'vincular-dono':
        return vincular_dono(d, ip, usuario_id)
    if acao_rota in painel_rotas:
        return painel_rotas[acao_rota](d, ip, usuario_id=usuario_id)
    if acao_rota == 'runner':
        _limitar(f'runner:{ip}', 30, 60)
        return runner_sync(d, url_site)
    if acao_rota == 'licenca':
        _limitar(f'licenca:{ip}:{str(d.get("bot_id"))[:20]}', 60, 60)
        return licenca(d)
    if acao_rota == 'instancia':
        return instancia(d, ip, url_site)
    if acao_rota == 'emojis-filho':
        _limitar(f'emojis:{ip}:{str(d.get("bot_id"))[:20]}', 20, 60)
        return emojis_filho(d)
    if acao_rota == 'pagador-filho':
        _limitar(f'pagador:{ip}:{str(d.get("bot_id"))[:20]}', 10, 60)
        return pagador_filho(d)
    if acao_rota == 'filho-sync':
        return filho_sync(d)
    raise ErroBotPai('Rota inexistente.', 404)


# ------------------------------------------------------------------ comandos do Telegram (admin)
def instalar_comandos(bot, eh_admin, eh_dono, url_site_fn):
    from telebot import types
    def admin_only(message):
        return message.chat.type == 'private' and eh_admin(message.from_user.id)

    @bot.message_handler(commands=['gerarkey'], func=admin_only)
    def _gerarkey(message):
        partes = (message.text or '').split()
        try:
            duracao = partes[1] if len(partes) > 1 else '30d'
            quantidade = partes[2] if len(partes) > 2 else 1
            keys, segundos = gerar_keys(duracao, quantidade, criada_por=message.from_user.id)
        except (ErroBotPai, ValueError) as erro:
            bot.reply_to(message, f'❌ {getattr(erro, "msg", erro)}\n\nUso: <code>/gerarkey 30d 5</code> '
                                  '(duracao: 12h, 1d, 7d, 30d, 1m, 1a; quantidade opcional)', parse_mode='HTML')
            return
        lista = '\n'.join(f'<code>{k}</code>' for k in keys)
        site = (url_site_fn() or '').rstrip('/')
        bot.reply_to(message,
                     f'🔑 <b>{len(keys)} key(s) de {duracao_texto(segundos)}</b>\n\n{lista}\n\n'
                     f'O cliente resgata em: {site}/botpai', parse_mode='HTML', disable_web_page_preview=True)

    @bot.message_handler(commands=['pagador'], func=admin_only)
    def _pagador(message):
        texto = (message.text or '').split(maxsplit=1)
        argumento = texto[1].strip() if len(texto) > 1 else ''
        if not argumento:
            atual = _pagador_padrao()
            estado = (f'<b>{escape(atual["nome"])}</b> · CPF ***.{atual["cpf"][3:6]}.***-{atual["cpf"][-2:]}'
                      if atual else 'nenhum (usa pessoas.json)')
            bot.reply_to(message, f'💳 <b>Pagador padrão das cobranças PIX</b>\n\nAtual: {estado}\n\n'
                                  'Definir: <code>/pagador Nome Completo 12345678909</code>\n'
                                  'Remover: <code>/pagador remover</code>\n\n'
                                  'Vale para a loja principal e para as lojas filhas da hospedagem da '
                                  'equipe que não tiverem pagador próprio no painel.', parse_mode='HTML')
            return
        if argumento.lower() == 'remover':
            salvar_pagador_padrao(None, None)
            bot.reply_to(message, '✅ Pagador padrão removido.')
            return
        partes = argumento.split()
        cpf = re.sub(r'\D', '', partes[-1]) if partes else ''
        nome = ' '.join(partes[:-1]).strip()
        if not _cpf_valido(cpf) or not 3 <= len(nome) <= 80 or not re.fullmatch(r"[A-Za-zÀ-ÿ' .-]+", nome):
            bot.reply_to(message, '❌ Use: <code>/pagador Nome Completo 12345678909</code> (CPF válido, só números).',
                         parse_mode='HTML')
            return
        salvar_pagador_padrao(nome, cpf)
        try:
            bot.delete_message(message.chat.id, message.message_id)  # tira o CPF do histórico do chat
        except Exception:
            pass
        bot.send_message(message.chat.id, f'✅ Pagador padrão salvo: <b>{escape(nome)}</b> · CPF ***.{cpf[3:6]}.***-{cpf[-2:]}\n'
                                          'As lojas filhas que usam o padrão vão reiniciar para aplicar.',
                         parse_mode='HTML')

    @bot.message_handler(commands=['keys'], func=admin_only)
    def _keys(message):
        linhas = []
        for k in listar_keys(25):
            if k['revogada']:
                estado = '⛔ cancelada'
            elif k['usada_em']:
                estado = f'✅ usada em {k["bot_id"]}'
            else:
                estado = '🟢 livre'
            linhas.append(f'<code>{k["codigo"]}</code> — {duracao_texto(k["duracao_seg"])} — {estado}')
        bot.reply_to(message, '🔑 <b>Ultimas keys</b>\n\n' + ('\n'.join(linhas) or 'Nenhuma key gerada ainda.')
                     + '\n\nCancelar uma key livre: <code>/revogarkey KEY-...</code>', parse_mode='HTML')

    @bot.message_handler(commands=['revogarkey'], func=admin_only)
    def _revogar(message):
        partes = (message.text or '').split()
        ok = len(partes) > 1 and revogar_key(partes[1])
        bot.reply_to(message, '✅ Key cancelada.' if ok else '❌ Key nao encontrada ou ja usada.')

    @bot.message_handler(commands=['botsfilhos'], func=admin_only)
    def _bots(message):
        linhas = []
        for b in listar_bots():
            icone = {'ativo': '🟢' if b['online'] else '🟡', 'vencido': '🔴'}.get(b['status'], '⚪')
            linhas.append(f'{icone} <code>{b["id"]}</code> {escape(b["nome_loja"])} (@{escape(b["username"])})\n'
                          f'    dono <code>{b["dono_id"]}</code> · vence {b["expira_texto"]} · '
                          f'{b["estoque_modo"]} · {b["desejado"]}')
        bot.reply_to(message, '🤖 <b>Bots filhos</b>\n🟢 online · 🟡 ligado sem resposta/desligado · 🔴 vencido\n\n'
                     + ('\n'.join(linhas) or 'Nenhum bot filho ainda.')
                     + '\n\nDar mais tempo: <code>/estenderbot BF-XXXX 30d</code>', parse_mode='HTML')

    @bot.message_handler(commands=['estenderbot'], func=admin_only)
    def _estender(message):
        partes = (message.text or '').split()
        try:
            if len(partes) < 3:
                raise ErroBotPai('Uso: /estenderbot BF-XXXX 30d')
            nova = estender_bot(partes[1], partes[2])
            bot.reply_to(message, f'✅ Bot {partes[1].upper()} agora vence em {nova}.')
        except ErroBotPai as erro:
            bot.reply_to(message, f'❌ {erro.msg}')

    @bot.message_handler(commands=['botpai'], func=admin_only)
    def _botpai(message):
        site = (url_site_fn() or '').rstrip('/')
        texto = (
            '🤖 <b>BOT PAI — aluguel de bots</b>\n\n'
            f'Pagina do cliente: {site}/botpai\n\n'
            '<b>Comandos</b>\n'
            '<code>/gerarkey 30d 5</code> — gerar keys (12h, 1d, 7d, 30d, 1m, 1a)\n'
            '<code>/keys</code> — ultimas keys\n'
            '<code>/revogarkey KEY-...</code> — cancelar key livre\n'
            '<code>/botsfilhos</code> — bots alugados\n'
            '<code>/estenderbot BF-XXXX 7d</code> — dar mais tempo\n'
        )
        if eh_dono(message.from_user.id):
            texto += (
                '\n<b>Hospedagem no proprio servidor</b>\n'
                'O start.py inicia o gerenciador local conforme settings/botpai.json (1 filho por padrao).\n\n'
                '<b>Gerenciador externo (opcional)</b>\n'
                'Em bot_pai/gerenciador.json coloque:\n'
                f'<code>{{"api_url": "{site}", "runner_key": "{runner_key()}"}}</code>\n'
                'e rode: <code>python bot_pai/gerenciador.py</code>\n\n'
                '⚠️ A runner_key da acesso aos tokens dos bots filhos. Nao compartilhe.'
            )
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.row(types.InlineKeyboardButton('🔑 Key de 1 dia', callback_data='bpkey:1d'),
                   types.InlineKeyboardButton('🔑 Key de 7 dias', callback_data='bpkey:7d'))
        markup.row(types.InlineKeyboardButton('🔑 Key de 1 mês', callback_data='bpkey:1m'),
                   types.InlineKeyboardButton('✏️ Prazo / quantidade', callback_data='bpkey:custom'))
        markup.row(types.InlineKeyboardButton('📋 Ver keys', callback_data='bpkey:list'))
        bot.reply_to(message, texto, parse_mode='HTML', disable_web_page_preview=True, reply_markup=markup)

    def _prazo_personalizado(message):
        if not admin_only(message):
            return
        import copy
        mensagem = copy.copy(message)
        mensagem.text = '/gerarkey ' + (message.text or '')
        _gerarkey(mensagem)

    @bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith('bpkey:'))
    def _gerar_por_botao(call):
        if call.message.chat.type != 'private' or not eh_admin(call.from_user.id):
            bot.answer_callback_query(call.id, 'Acesso restrito.', show_alert=True)
            return
        import copy
        mensagem = copy.copy(call.message)
        mensagem.from_user = call.from_user
        acao = call.data.split(':', 1)[-1]
        bot.answer_callback_query(call.id)
        if acao == 'list':
            _keys(mensagem)
        elif acao == 'custom':
            pedido = bot.send_message(call.message.chat.id, 'Envie prazo e quantidade. Exemplos: 1d 1 ou 1m 5.',
                                      reply_markup=types.ForceReply())
            bot.register_next_step_handler(pedido, _prazo_personalizado)
        elif acao in ('1d', '7d', '1m'):
            mensagem.text = '/gerarkey ' + acao + ' 1'
            _gerarkey(mensagem)

    @bot.callback_query_handler(func=lambda call: call.data == 'botpai_admin')
    def _abrir_botpai(call):
        if call.message.chat.type != 'private' or not eh_admin(call.from_user.id):
            bot.answer_callback_query(call.id, 'Acesso restrito.', show_alert=True)
            return
        import copy
        mensagem = copy.copy(call.message)
        mensagem.from_user = call.from_user
        bot.answer_callback_query(call.id)
        _botpai(mensagem)
