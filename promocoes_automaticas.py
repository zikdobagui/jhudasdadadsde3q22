"""Promoções ocasionais, com agenda e preferências persistentes.

Mensagens saem para um cliente por vez; ofertas de produtos, para todos em cada rodada.

O recurso começa desligado. Ativação nunca dispara uma transmissão imediata.
O SQLite reserva a tentativa e a próxima janela antes da chamada ao Telegram,
evitando rajadas após reinício, falhas ou dois workers concorrentes.
"""
import json
import math
import os
from pathlib import Path
import random
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta

import pytz

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / 'settings' / 'promocoes_automaticas.json'
DB_PATH = BASE_DIR / 'database' / 'promocoes_automaticas.db'
USERS_DIR = BASE_DIR / 'database' / 'users'
TZ = pytz.timezone('America/Sao_Paulo')
CONTEUDOS = ('mensagens', 'produtos')
PADRAO = {
    'ativo': False,
    'conteudo': 'mensagens',   # 'produtos': cada envio oferta um produto do catálogo
    'texto': ('✨ Novidades e ofertas esperam por você, {nome}! Abra o catálogo e confira.\n'
              '🛍️ Que tal comprar um produto hoje, {nome}? Tem coisa nova no catálogo!\n'
              '🔥 Ofertas da semana no ar! Dá uma olhada antes que acabe o estoque.\n'
              '🎁 {nome}, que tal se dar um presente hoje? Confira as promoções da loja.'),
    'intervalo_min_minutos': 30,
    'intervalo_max_minutos': 90,
    'limite_diario': 20,
    'intervalo_cliente_horas': 72,
    'hora_inicio': 9,
    'hora_fim': 20,
}
INTERVALO_WORKER = 30
PAUSA_RODADA = 0.05   # abaixo do teto de ~30 mensagens/s do Telegram
ESPERA_429_MAXIMA = 60
FALHAS_SEGUIDAS = 5
_lock = threading.RLock()
_worker = None
_workers_lock = threading.Lock()


def _inteiro(valor, campo, minimo, maximo):
    if isinstance(valor, bool):
        raise ValueError(f'{campo}: informe um número inteiro.')
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        raise ValueError(f'{campo}: informe um número inteiro.')
    if not math.isfinite(numero) or not numero.is_integer() or not minimo <= numero <= maximo:
        raise ValueError(f'{campo}: use um inteiro de {minimo} a {maximo}.')
    return int(numero)


def _mensagens(texto):
    """Cada linha não vazia é uma mensagem; o envio sorteia uma."""
    return [linha.strip() for linha in str(texto or '').splitlines() if linha.strip()]


def _validar(dados, base=None):
    if not isinstance(dados, dict):
        raise ValueError('Configuração inválida.')
    cfg = dict(base or PADRAO)
    if 'ativo' in dados:
        if not isinstance(dados['ativo'], bool):
            raise ValueError('Ativo deve ser verdadeiro ou falso.')
        cfg['ativo'] = dados['ativo']
    if 'conteudo' in dados:
        if dados['conteudo'] not in CONTEUDOS:
            raise ValueError('Escolha enviar mensagens ou ofertas de produtos.')
        cfg['conteudo'] = dados['conteudo']
    if 'texto' in dados:
        if not isinstance(dados['texto'], str):
            raise ValueError('Informe o texto da promoção.')
        mensagens = _mensagens(dados['texto'])
        if not mensagens:
            raise ValueError('Escreva pelo menos uma mensagem.')
        if any(len(m) > 1500 for m in mensagens):
            raise ValueError('Cada mensagem (cada linha) deve ter até 1500 caracteres.')
        if len(mensagens) > 50:
            raise ValueError('Use no máximo 50 mensagens (uma por linha).')
        cfg['texto'] = '\n'.join(mensagens)
    for chave, minimo, maximo in (
        ('intervalo_min_minutos', 15, 1440), ('intervalo_max_minutos', 15, 1440),
        ('limite_diario', 1, 100), ('intervalo_cliente_horas', 24, 720),
        ('hora_inicio', 0, 23), ('hora_fim', 0, 23),
    ):
        if chave in dados:
            cfg[chave] = _inteiro(dados[chave], chave, minimo, maximo)
    if cfg['intervalo_min_minutos'] > cfg['intervalo_max_minutos']:
        raise ValueError('O intervalo mínimo não pode superar o máximo.')
    if cfg['hora_inicio'] >= cfg['hora_fim']:
        raise ValueError('O horário inicial deve ser anterior ao horário final.')
    return cfg


def configuracao():
    """Arquivo ausente ou inválido desliga os envios, sem arriscar defaults ativos."""
    try:
        with open(CONFIG_PATH, encoding='utf-8-sig') as arquivo:
            return _validar(json.load(arquivo))
    except (OSError, ValueError, TypeError):
        return dict(PADRAO)


def _con():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=15000')
    con.executescript('''
        CREATE TABLE IF NOT EXISTS meta(chave TEXT PRIMARY KEY, valor TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS clientes(
            user_id INTEGER PRIMARY KEY,
            ultimo_envio REAL NOT NULL DEFAULT 0,
            recusou INTEGER NOT NULL DEFAULT 0,
            bloqueado INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS envios(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            reservado_em REAL NOT NULL,
            dia TEXT NOT NULL,
            status TEXT NOT NULL,
            erro TEXT NOT NULL DEFAULT '',
            finalizado_em REAL
        );
        CREATE INDEX IF NOT EXISTS envios_dia ON envios(dia);
    ''')
    if 'produto' not in {c['name'] for c in con.execute('PRAGMA table_info(envios)')}:
        try:
            con.execute("ALTER TABLE envios ADD COLUMN produto TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as erro:   # outro worker criou a coluna primeiro
            if 'duplicate column' not in str(erro):
                con.close()
                raise
    return con


def _meta(con, chave, padrao=0):
    row = con.execute('SELECT valor FROM meta WHERE chave=?', (chave,)).fetchone()
    if not row:
        return padrao
    try:
        return float(row[0])
    except ValueError:
        return padrao


def _gravar_meta(con, chave, valor):
    con.execute('INSERT INTO meta(chave,valor) VALUES(?,?) '
                'ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor', (chave, str(valor)))


def _local(agora):
    return datetime.fromtimestamp(agora, TZ)


def _janela(agora, cfg):
    """Retorna agora se estiver no horário permitido, senão a próxima abertura."""
    local = _local(agora)
    if cfg['hora_inicio'] <= local.hour < cfg['hora_fim']:
        return agora
    dia = local.date()
    if local.hour >= cfg['hora_fim']:
        dia += timedelta(days=1)
    inicio = datetime.combine(dia, datetime.min.time()).replace(hour=cfg['hora_inicio'])
    return TZ.localize(inicio).timestamp()


def _proximo(agora, cfg):
    intervalo = random.uniform(cfg['intervalo_min_minutos'] * 60,
                               cfg['intervalo_max_minutos'] * 60)
    return _janela(agora + intervalo, cfg)


def salvar_config(dados):
    """Salva atomicamente e agenda a primeira tentativa, sem enviar mensagens."""
    with _lock:
        antigo = configuracao()
        cfg = _validar(dados, antigo)
        caminho = Path(CONFIG_PATH)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        con = _con()
        tmp = None
        try:
            con.execute('BEGIN IMMEDIATE')
            fd, tmp = tempfile.mkstemp(prefix='promocoes-', suffix='.tmp', dir=str(caminho.parent))
            with os.fdopen(fd, 'w', encoding='utf-8') as arquivo:
                json.dump(cfg, arquivo, ensure_ascii=False, indent=2)
                arquivo.flush()
                os.fsync(arquivo.fileno())
            os.replace(tmp, caminho)
            tmp = None
            agora = time.time()
            if not cfg['ativo']:
                _gravar_meta(con, 'proximo_envio', 0)
            elif (not antigo['ativo'] or not _meta(con, 'proximo_envio') or
                  any(cfg[chave] != antigo[chave] for chave in
                      ('intervalo_min_minutos', 'intervalo_max_minutos', 'hora_inicio', 'hora_fim'))):
                proximo = max(_proximo(agora, cfg), _meta(con, 'adiado_ate'))
                _gravar_meta(con, 'proximo_envio', _janela(proximo, cfg))
            con.commit()
        except Exception:
            if con.in_transaction:
                con.rollback()
            raise
        finally:
            con.close()
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    return estado()


def estado(agora=None):
    agora = time.time() if agora is None else float(agora)
    cfg = configuracao()
    con = _con()
    try:
        dia = _local(agora).strftime('%Y-%m-%d')
        contagem = con.execute("SELECT COUNT(*) total, SUM(status='enviado') ok FROM envios WHERE dia=?", (dia,)).fetchone()
        ultimo = con.execute('SELECT reservado_em,status,erro,produto FROM envios ORDER BY id DESC LIMIT 1').fetchone()
        status = {
            'proximo_envio': (_meta(con, 'proximo_envio') or None) if cfg['ativo'] else None,
            'enviados_hoje': int(contagem['ok'] or 0),
            'tentativas_hoje': int(contagem['total']),
            'optouts': con.execute('SELECT COUNT(*) FROM clientes WHERE recusou=1').fetchone()[0],
            'bloqueados': con.execute('SELECT COUNT(*) FROM clientes WHERE bloqueado=1').fetchone()[0],
            'ultimo_envio': ultimo['reservado_em'] if ultimo else None,
            'ultimo_status': ultimo['status'] if ultimo else '',
            'ultimo_erro': ultimo['erro'] if ultimo else '',
            'ultimo_produto': ultimo['produto'] if ultimo else '',
            'sem_produtos': cfg['conteudo'] == 'produtos' and bool(_meta(con, 'sem_produtos')),
            'fuso': 'America/Sao_Paulo',
        }
        return {'config': cfg, 'status': status}
    finally:
        con.close()


def definir_preferencia(user_id, receber):
    user_id = _inteiro(user_id, 'ID', 1, 10**13 - 1)
    if not isinstance(receber, bool):
        raise ValueError('Preferência inválida.')
    con = _con()
    try:
        con.execute('BEGIN IMMEDIATE')
        con.execute('INSERT INTO clientes(user_id,recusou,bloqueado) VALUES(?,?,0) '
                    'ON CONFLICT(user_id) DO UPDATE SET recusou=excluded.recusou, '
                    'bloqueado=CASE WHEN excluded.recusou=0 THEN 0 ELSE clientes.bloqueado END',
                    (user_id, int(not receber)))
        con.commit()
    finally:
        con.close()
    return {'ok': True, 'receber': receber}


def _verdadeiro(valor):
    return valor is True or str(valor).strip().lower() in ('true', '1', 'on', 'sim')


def _em_pausa(row, agora, cfg):
    return bool(row['recusou'] or row['bloqueado'] or
                row['ultimo_envio'] and agora - row['ultimo_envio'] < cfg['intervalo_cliente_horas'] * 3600)


def _candidatos(con, agora, cfg):
    estados = {row['user_id']: row for row in con.execute('SELECT * FROM clientes')}
    elegiveis = []
    for arquivo in Path(USERS_DIR).glob('*.json'):
        if arquivo.is_symlink() or not re.fullmatch(r'[1-9]\d{0,15}', arquivo.stem):
            continue
        uid = int(arquivo.stem)
        if uid >= 10**13:  # WEB_BASE: IDs sintéticos de contas somente do site.
            continue
        row = estados.get(uid)
        if row and _em_pausa(row, agora, cfg):
            continue
        try:
            with arquivo.open(encoding='utf-8-sig') as entrada:
                dados = json.load(entrada)
            if not isinstance(dados, dict) or _verdadeiro(dados.get('banned', False)):
                continue
            if 'id' in dados and str(dados['id']) != str(uid):
                continue
            # Contas apenas do site não se tornam alvos por terem cadastro local.
            if dados.get('origem') in ('site', 'email') and not dados.get('telegram_id'):
                continue
            nome = dados.get('nome') or dados.get('first_name') or dados.get('username') or 'cliente'
            nome = ' '.join(str(nome).split())[:80] or 'cliente'
            elegiveis.append((uid, nome))
        except (OSError, ValueError, TypeError):
            continue
    return elegiveis


def _erro_telegram(erro):
    codigo = getattr(erro, 'error_code', None)
    retorno = getattr(erro, 'result_json', None)
    if isinstance(retorno, dict):
        codigo = codigo or retorno.get('error_code')
    try:
        codigo = int(codigo or 0)
    except (TypeError, ValueError):
        codigo = 0
    parametros = (retorno.get('parameters') or {}) if isinstance(retorno, dict) else {}
    try:
        espera = max(0, float(parametros.get('retry_after') or 0))
    except (TypeError, ValueError):
        espera = 0
    descricao = str(retorno.get('description') if isinstance(retorno, dict) else str(erro)).lower()
    bloqueado = codigo == 403 or codigo == 400 and any(
        p in descricao for p in ('chat not found', 'user is deactivated', 'bot was blocked', 'user not found'))
    return codigo, espera, bloqueado


def _renderizar(texto, nome):
    """Compartilha o espaço disponível entre os {nome}, sem quebrar pares UTF-16."""
    quantidade = texto.count('{nome}')
    if not quantidade:
        return texto
    fixo = len(texto.replace('{nome}', '').encode('utf-16-le')) // 2
    limite_nome = max(1, (4000 - fixo) // quantidade)
    nome = nome.encode('utf-16-le')[:limite_nome * 2].decode('utf-16-le', errors='ignore')
    return texto.replace('{nome}', nome)


_ofertas_fns = None


def definir_ofertas(catalogo, botao, imagem=None, titulo=None):
    """O bot informa o catálogo (formato de catalogo_precos), o callback que abre o produto,
    a imagem e o nome de exibição dele."""
    global _ofertas_fns
    _ofertas_fns = (catalogo, botao, imagem, titulo)


def _produtos_para_ofertar():
    """Só o que dá para vender agora: com estoque, preço que cobre o custo e saldo no fornecedor."""
    if _ofertas_fns is None:
        return []
    try:
        catalogo = _ofertas_fns[0]()
        saldos = catalogo.get('saldos') or {}
        produtos = []
        for item in catalogo['itens']:
            custo, saldo = float(item.get('custo') or 0), saldos.get(item.get('origem'))
            if item['estoque'] < 1 or item['preco'] <= 0 or item['preco'] < custo:
                continue
            if saldo is not None and saldo + 0.001 < custo:
                continue
            produtos.append(item)
        return produtos
    except Exception as erro:
        print(f'[PROMOCOES] Catálogo indisponível: {type(erro).__name__}', flush=True)
        return []


def _escolher_produto(con, produtos):
    """Sorteia entre os que ainda não foram ofertados; depois, repete o mais antigo."""
    vistos = {r['produto']: r['ultimo'] for r in con.execute(
        "SELECT produto,MAX(id) ultimo FROM envios WHERE produto<>'' GROUP BY produto")}
    ineditos = [p for p in produtos if p['nome'] not in vistos]
    return random.choice(ineditos) if ineditos else min(produtos, key=lambda p: vistos[p['nome']])


def _reais(valor):
    return 'R$ ' + f'{valor:,.2f}'.translate(str.maketrans(',.', '.,'))


def _texto_oferta(mensagem, produto):
    titulo = _ofertas_fns[3]
    linhas = [mensagem, '', f"🛍️ {titulo(produto['nome']) if titulo else produto['nome']}",
              f"💰 {_reais(produto['preco'])}"]
    if str(produto.get('duracao') or '').isdigit():
        dias = int(produto['duracao'])
        linhas.append(f"⏳ {dias} {'dia' if dias == 1 else 'dias'}")
    linhas.append(f"📦 {produto['estoque']} em estoque")
    return '\n'.join(linhas)


def _enviar(bot, uid, texto, markup, produto):
    imagem = _ofertas_fns[2] if produto and _ofertas_fns else None
    caminho = imagem(produto['nome']) if imagem else None
    if caminho and len(texto.encode('utf-16-le')) // 2 <= 1024:   # limite da legenda
        try:
            with open(caminho, 'rb') as foto:
                enviada = bot.send_photo(uid, produto.get('foto_id') or foto, caption=texto, reply_markup=markup)
            fotos = getattr(enviada, 'photo', None)
            if isinstance(fotos, list) and fotos:   # os próximos da rodada não reenviam o arquivo
                produto['foto_id'] = fotos[-1].file_id
            return
        except Exception as erro:
            codigo, _, bloqueado = _erro_telegram(erro)
            if not isinstance(erro, OSError) and (codigo != 400 or bloqueado):
                raise   # só imagem recusada ou ilegível cai para o texto
    bot.send_message(uid, texto, reply_markup=markup, disable_web_page_preview=True)


def ciclo(bot, agora=None):
    """Uma iteração: uma mensagem para um cliente ou uma oferta para todos os que podem receber."""
    agora = time.time() if agora is None else float(agora)
    resultado = _passo(bot, agora)
    if resultado['acao'] == 'ofertar':
        return _ofertar_a_todos(bot, resultado['fila'], resultado['produto'], agora, resultado['proximo_envio'])
    return resultado


def _passo(bot, agora):
    with _lock:
        cfg = configuracao()
        if not cfg['ativo']:
            return {'acao': 'desativado', 'proximo_envio': None}
        con = _con()
        produtos = None
        try:
            # O catálogo pode vir da internet: consulta só na hora do envio e fora da transação.
            if (cfg['conteudo'] == 'produtos' and _janela(agora, cfg) == agora and
                    0 < max(_meta(con, 'proximo_envio'), _meta(con, 'adiado_ate')) <= agora):
                produtos = _produtos_para_ofertar()
            con.execute('BEGIN IMMEDIATE')
            # Reler depois de adquirir a reserva também serializa com salvar_config.
            cfg = configuracao()
            if not cfg['ativo']:
                con.rollback()
                return {'acao': 'desativado', 'proximo_envio': None}
            proximo = _meta(con, 'proximo_envio')
            adiado_ate = _meta(con, 'adiado_ate')
            if not proximo:
                proximo = _proximo(agora, cfg)
                _gravar_meta(con, 'proximo_envio', proximo)
                con.commit()
                return {'acao': 'agendado', 'proximo_envio': proximo}
            if _janela(agora, cfg) != agora:
                proximo = max(proximo, _janela(agora, cfg), adiado_ate)
                _gravar_meta(con, 'proximo_envio', proximo)
                con.commit()
                return {'acao': 'fora_horario', 'proximo_envio': proximo}
            if max(proximo, adiado_ate) > agora:
                con.commit()
                return {'acao': 'aguardando', 'proximo_envio': max(proximo, adiado_ate)}
            dia = _local(agora).strftime('%Y-%m-%d')
            tentativas = con.execute('SELECT COUNT(*) FROM envios WHERE dia=?', (dia,)).fetchone()[0]
            ofertar = cfg['conteudo'] == 'produtos'
            if not ofertar and tentativas >= cfg['limite_diario']:
                amanha = (_local(agora) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                proximo = _janela(amanha, cfg)
                _gravar_meta(con, 'proximo_envio', proximo)
                con.commit()
                return {'acao': 'limite_diario', 'proximo_envio': proximo}
            if ofertar and produtos is None:   # a opção mudou agora: consulta no próximo ciclo
                con.rollback()
                return {'acao': 'aguardando', 'proximo_envio': proximo}
            candidatos = _candidatos(con, agora, cfg)
            proximo = _proximo(agora, cfg)
            _gravar_meta(con, 'proximo_envio', proximo)
            if ofertar:
                _gravar_meta(con, 'sem_produtos', int(not produtos))
                if not produtos:
                    con.commit()
                    return {'acao': 'sem_produtos', 'proximo_envio': proximo}
            if not candidatos:
                con.commit()
                return {'acao': 'sem_clientes', 'proximo_envio': proximo}
            if ofertar:
                produto = _escolher_produto(con, produtos)
                con.commit()
                return {'acao': 'ofertar', 'proximo_envio': proximo, 'fila': candidatos, 'produto': produto}
            uid, nome = random.choice(candidatos)
            produto = None
            envio_id = _reservar(con, uid, agora, produto)
            con.commit()
        except Exception:
            if con.in_transaction:
                con.rollback()
            raise
        finally:
            con.close()
        return _entregar(bot, uid, nome, produto, agora, proximo, envio_id)


def _reservar(con, uid, agora, produto):
    con.execute('INSERT INTO clientes(user_id,ultimo_envio) VALUES(?,?) '
                'ON CONFLICT(user_id) DO UPDATE SET ultimo_envio=excluded.ultimo_envio', (uid, agora))
    return con.execute("INSERT INTO envios(user_id,reservado_em,dia,status,produto) VALUES(?,?,?,'reservado',?)",
                       (uid, agora, _local(agora).strftime('%Y-%m-%d'), produto['nome'] if produto else '')).lastrowid


def _ofertar_a_todos(bot, fila, produto, inicio, proximo):
    """Manda o produto da rodada a cada cliente da fila, sem segurar o _lock do painel."""
    produto, relogio = dict(produto), time.monotonic()
    ultimo, enviados, falhas = {'acao': 'cancelado', 'proximo_envio': proximo}, 0, 0
    for uid, nome in fila:
        agora = inicio + time.monotonic() - relogio
        cfg = configuracao()
        if not cfg['ativo'] or cfg['conteudo'] != 'produtos' or _janela(agora, cfg) != agora:
            break
        con = _con()
        try:
            con.execute('BEGIN IMMEDIATE')
            row = con.execute('SELECT * FROM clientes WHERE user_id=?', (uid,)).fetchone()
            if row and _em_pausa(row, agora, cfg):   # saiu da lista ou outro worker já enviou
                con.rollback()
                continue
            envio_id = _reservar(con, uid, inicio, produto)   # mesmo horário para todos: a pausa vence junta
            con.commit()
        finally:
            con.close()
        ultimo = _entregar(bot, uid, nome, produto, agora, proximo, envio_id)
        enviados += ultimo['acao'] == 'enviado'
        if ultimo.get('codigo') == 429:   # espera longa: quem faltou, inclusive este, fica para a próxima rodada
            con = _con()
            try:
                con.execute('UPDATE clientes SET ultimo_envio=? WHERE user_id=?', (row['ultimo_envio'] if row else 0, uid))
            finally:
                con.close()
            break
        # Sem código do Telegram é queda de rede: para antes de gastar a vez da base inteira.
        falhas = falhas + 1 if ultimo['acao'] == 'falha' and not ultimo.get('codigo') else 0
        if falhas >= FALHAS_SEGUIDAS:
            break
        time.sleep(PAUSA_RODADA)
    print(f"[PROMOCOES] Oferta de {produto['nome']}: {enviados} de {len(fila)} clientes", flush=True)
    return {**ultimo, 'enviados': enviados}


def _entregar(bot, uid, nome, produto, agora, proximo, envio_id):
    # Opt-out/desativação prevalecem inclusive sobre uma reserva recém-criada.
    atual = configuracao()
    con = _con()
    try:
        preferencia = con.execute('SELECT recusou,bloqueado FROM clientes WHERE user_id=?', (uid,)).fetchone()
        if not atual['ativo'] or preferencia['recusou'] or preferencia['bloqueado']:
            con.execute("UPDATE envios SET status='cancelado',finalizado_em=? WHERE id=?", (agora, envio_id))
            return {'acao': 'cancelado', 'proximo_envio': proximo}
    finally:
        con.close()
    from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    markup = InlineKeyboardMarkup()
    if produto:
        markup.row(InlineKeyboardButton(f"🛒 Comprar por {_reais(produto['preco'])}",
                                        callback_data=_ofertas_fns[1](produto['nome'])))
    url_loja = _url_loja(uid)
    if url_loja:
        markup.row(InlineKeyboardButton('🏪 Abrir loja' if produto else '🛒 Abrir loja', web_app=WebAppInfo(url=url_loja)))
    markup.row(InlineKeyboardButton('🛍️ Ver catálogo', callback_data='servicos'))
    markup.row(InlineKeyboardButton('Parar promoções', callback_data='promo_auto:parar'))
    texto = _renderizar(random.choice(_mensagens(atual['texto']) or _mensagens(PADRAO['texto'])), nome)
    if produto:
        texto = _texto_oferta(texto, produto)
    codigo, espera, bloqueado = 0, 0, False
    for tentativa in range(3):
        try:
            _enviar(bot, uid, texto, markup, produto)
            codigo, status, erro_resumo = 0, 'enviado', ''
        except Exception as erro:
            codigo, espera, bloqueado = _erro_telegram(erro)
            status = 'falha'
            erro_resumo = f'Telegram {codigo}' if codigo else type(erro).__name__
        if not produto or codigo != 429 or espera > ESPERA_429_MAXIMA or tentativa == 2:
            break
        time.sleep(espera + 1)   # pausa curta pedida pelo Telegram: a rodada segue depois dela
    con = _con()
    try:
        con.execute('BEGIN IMMEDIATE')
        con.execute('UPDATE envios SET status=?,erro=?,finalizado_em=? WHERE id=?',
                    (status, erro_resumo, agora, envio_id))
        if bloqueado:
            con.execute('UPDATE clientes SET bloqueado=1 WHERE user_id=?', (uid,))
        if codigo == 429:
            proximo = _janela(max(proximo, agora + max(espera, 60)), atual)
            _gravar_meta(con, 'adiado_ate', max(_meta(con, 'adiado_ate'), proximo))
            _gravar_meta(con, 'proximo_envio', max(_meta(con, 'proximo_envio'), proximo))
        con.commit()
    finally:
        con.close()
    return {'acao': status, 'proximo_envio': proximo, 'cliente_id': uid, 'codigo': codigo}


_url_loja_fn = None


def definir_url_loja(fn):
    """O bot informa como montar o link da loja web do cliente (Pai ou filho)."""
    global _url_loja_fn
    _url_loja_fn = fn


def _url_loja(uid):
    if _url_loja_fn is None:
        return None
    try:
        url = str(_url_loja_fn(uid) or '').strip()
    except Exception:
        return None
    return url if url.startswith('https://') else None


def instalar_handlers(bot):
    """Registrar antes dos handlers genéricos para o cliente conseguir sair da lista."""
    if getattr(bot, '_promocoes_handlers', False) is True:
        return
    def privado(message):
        return getattr(getattr(message, 'chat', None), 'type', None) == 'private'
    @bot.message_handler(commands=['pararpromocoes'], func=privado)
    def parar(message):
        definir_preferencia(message.from_user.id, False)
        bot.reply_to(message, 'Promoções automáticas desativadas para você. Para voltar, envie /receberpromocoes.')
    @bot.message_handler(commands=['receberpromocoes'], func=privado)
    def receber(message):
        definir_preferencia(message.from_user.id, True)
        bot.reply_to(message, 'Você pode voltar a receber promoções ocasionais. Para parar, envie /pararpromocoes.')
    @bot.callback_query_handler(func=lambda call: getattr(call, 'data', None) == 'promo_auto:parar')
    def parar_callback(call):
        mensagem = getattr(call, 'message', None)
        if mensagem is None or not privado(mensagem) or mensagem.chat.id != call.from_user.id:
            bot.answer_callback_query(call.id, 'Use /pararpromocoes no privado do bot.', show_alert=True)
            return
        definir_preferencia(call.from_user.id, False)
        bot.answer_callback_query(call.id, 'Você não receberá mais promoções automáticas.', show_alert=True)
        try:
            bot.edit_message_reply_markup(chat_id=mensagem.chat.id, message_id=mensagem.message_id, reply_markup=None)
        except Exception:
            pass
    bot._promocoes_handlers = True


def iniciar(bot):
    """Uma thread por processo; workers adicionais continuam protegidos pelo SQLite."""
    global _worker
    with _workers_lock:
        if _worker is not None and _worker.is_alive():
            return _worker
        def executar():
            while True:
                time.sleep(INTERVALO_WORKER)
                try:
                    ciclo(bot)
                except Exception as erro:
                    print(f'[PROMOCOES] Ciclo adiado: {type(erro).__name__}', flush=True)
        _worker = threading.Thread(target=executar, daemon=True, name='promocoes-automaticas')
        _worker.start()
        return _worker
