# -*- coding: utf-8 -*-
"""Emojis premium em TUDO que o bot manda.

Toda mensagem, legenda e botão passa por aqui (bot.py embrulha send_message, send_photo,
edit_message_text... e o to_dict dos botões). Cada emoji comum que tem um ID premium
conhecido vira <tg-emoji emoji-id="...">, ou o ícone animado do botão.

De onde vêm os IDs (o Telegram não tem um "ID premium" para cada emoji comum):
1. alguns IDs fixos que já eram usados pela loja (EMOJIS_PADRAO de boas_vindas.py);
2. os emojis da mensagem de boas-vindas (settings/credenciais.json -> boas_vindas.emojis);
3. database/emojis_premium.json: o que o dono/admin manda no privado do bot. Quando ele manda
   um emoji premium, o bot salva esse emoji E importa o pacote inteiro de onde ele veio,
   então mandar 1 emoji de um pacote completo já deixa centenas de emojis animados.

Mensagens em texto puro (sem parse_mode) que tenham algum desses emojis são convertidas para
HTML (com escape) para poderem levar o emoji animado. Markdown fica como está.
"""
import html
import json
import os
import re
import threading

ARQ = os.path.join('database', 'emojis_premium.json')
CRED = os.path.join('settings', 'credenciais.json')
MAX_POR_MENSAGEM = 90          # o Telegram limita a quantidade de emojis customizados por mensagem
MAX_PACOTES = 40
_ID_RE = re.compile(r'\d{5,25}')

_lock = threading.Lock()
_cache = {'chave': None, 'mapa': {}, 'regex': None}


def _sem_fe0f(texto):
    return str(texto).replace('️', '')


def _ler_json(caminho):
    try:
        with open(caminho, encoding='utf-8-sig') as f:
            dados = json.load(f)
        return dados if isinstance(dados, dict) else {}
    except (OSError, ValueError):
        return {}


def _mtime(caminho):
    try:
        return os.path.getmtime(caminho)
    except OSError:
        return 0


def _padrao():
    try:
        import boas_vindas
        return dict(boas_vindas.EMOJIS_PADRAO)
    except Exception:
        return {}


def _limpar(emojis):
    saida = {}
    for emoji, eid in (emojis or {}).items() if isinstance(emojis, dict) else ():
        emoji, eid = _sem_fe0f(emoji).strip(), str(eid or '').strip()
        if emoji and len(emoji) <= 64 and _ID_RE.fullmatch(eid):
            saida[emoji] = eid
    return saida


def mapa():
    """{emoji_sem_FE0F: custom_emoji_id}; relido só quando um dos arquivos muda."""
    chave = (ARQ, _mtime(ARQ), CRED, _mtime(CRED))
    with _lock:
        if _cache['chave'] == chave:
            return _cache['mapa']
        local = _ler_json(ARQ)
        bv = _ler_json(CRED).get('boas_vindas')
        m = _limpar(_padrao())
        m.update(_limpar(local.get('pacote')))           # emojis vindos de pacotes importados
        m.update(_limpar(bv.get('emojis') if isinstance(bv, dict) else None))
        m.update(_limpar(local.get('emojis')))           # os que o admin mandou um a um ganham
        chaves = sorted(m, key=len, reverse=True)
        _cache.update(chave=chave, mapa=m, regex=re.compile(
            '(' + '|'.join(re.escape(k).replace(r'️', '') + '️?' for k in chaves) + ')') if chaves else None)
        return m


def _regex():
    mapa()
    return _cache['regex']


def tem_emoji(texto):
    rx = _regex()
    return bool(rx and isinstance(texto, str) and rx.search(texto))


def aplicar(texto):
    """HTML do Telegram -> mesmo HTML com os emojis conhecidos como <tg-emoji>.

    Não mexe dentro de tags, de <code>/<pre>, de <tg-emoji> já existentes nem de links <a>
    (o texto do link aceita, mas um emoji dentro de href quebraria a URL; href fica dentro da tag)."""
    rx = _regex()
    if not rx or not isinstance(texto, str) or not texto:
        return texto
    m = _cache['mapa']
    feitos = len(re.findall(r'<tg-emoji\b', texto, flags=re.IGNORECASE))
    saida, bloqueio = [], 0
    for parte in re.split(r'(<[^>]*>)', texto):
        if parte.startswith('<') and parte.endswith('>'):
            nome = re.match(r'</?\s*([a-zA-Z-]+)', parte)
            nome = nome.group(1).lower() if nome else ''
            if nome in ('code', 'pre', 'tg-emoji'):
                bloqueio = max(bloqueio + (-1 if parte.startswith('</') else 1), 0)
            saida.append(parte)
            continue
        if bloqueio or feitos >= MAX_POR_MENSAGEM:
            saida.append(parte)
            continue

        def troca(achado):
            nonlocal feitos
            eid = m.get(_sem_fe0f(achado.group(1)))
            if not eid or feitos >= MAX_POR_MENSAGEM:
                return achado.group(1)
            feitos += 1
            return f'<tg-emoji emoji-id="{eid}">{achado.group(1)}</tg-emoji>'
        saida.append(rx.sub(troca, parte))
    return ''.join(saida)


def texto_puro_para_html(texto):
    """Texto sem parse_mode -> HTML equivalente com emojis premium (ou None se não precisa)."""
    if not tem_emoji(texto):
        return None
    return aplicar(html.escape(texto, quote=False))


def icone_botao(texto):
    """Botão que começa com emoji conhecido -> (id, texto sem o emoji). Senão (None, texto)."""
    rx = _regex()
    if not rx or not isinstance(texto, str):
        return None, texto
    inicio = texto.lstrip()
    achado = rx.match(inicio)
    if not achado:
        return None, texto
    resto = inicio[achado.end():].lstrip(' ️')
    if not resto.strip():
        return None, texto          # o Telegram não aceita botão com texto vazio
    return _cache['mapa'].get(_sem_fe0f(achado.group(1))), resto


# ------------------------------------------------------------------ aprender
def _gravar(dados):
    os.makedirs(os.path.dirname(ARQ) or '.', exist_ok=True)
    tmp = ARQ + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ARQ)


def salvar(emojis, pacote=None, nomes_pacotes=()):
    """Grava emojis mandados pelo admin (e, opcional, os de pacotes importados). Devolve o total."""
    with _lock:
        dados = _ler_json(ARQ)
        dados['emojis'] = {**_limpar(dados.get('emojis')), **_limpar(emojis)}
        if pacote:
            atual = _limpar(dados.get('pacote'))
            for emoji, eid in _limpar(pacote).items():
                atual.setdefault(emoji, eid)     # o primeiro pacote importado manda em cada emoji
            dados['pacote'] = atual
        if nomes_pacotes:
            lista = [p for p in dados.get('pacotes') or [] if isinstance(p, str)]
            for nome in nomes_pacotes:
                if nome not in lista:
                    lista.append(nome)
            dados['pacotes'] = lista[-MAX_PACOTES:]
        _gravar(dados)
        _cache['chave'] = None
    return len(mapa())


def limpar():
    with _lock:
        _gravar({'emojis': {}, 'pacote': {}, 'pacotes': []})
        _cache['chave'] = None
    return len(mapa())


def resumo():
    dados = _ler_json(ARQ)
    return {'total': len(mapa()), 'enviados': len(_limpar(dados.get('emojis'))),
            'pacotes': [p for p in dados.get('pacotes') or [] if isinstance(p, str)]}


def importar_pacotes(bot, ids):
    """Para cada custom_emoji_id, acha o pacote dele e devolve ({emoji: id} do pacote todo, [nomes])."""
    pacote, nomes = {}, []
    ids = [str(i) for i in ids if _ID_RE.fullmatch(str(i))][:200]
    if not ids:
        return pacote, nomes
    try:
        stickers = bot.get_custom_emoji_stickers(ids) or []
    except Exception as erro:
        print(f'[EMOJIS] Não consegui consultar os emojis: {erro}', flush=True)
        return pacote, nomes
    for nome in dict.fromkeys(getattr(s, 'set_name', None) for s in stickers):
        if not nome or len(nomes) >= 10:
            continue
        try:
            conjunto = bot.get_sticker_set(nome)
        except Exception as erro:
            print(f'[EMOJIS] Não consegui abrir o pacote {nome}: {erro}', flush=True)
            continue
        nomes.append(nome)
        for s in getattr(conjunto, 'stickers', None) or []:
            emoji, eid = getattr(s, 'emoji', None), getattr(s, 'custom_emoji_id', None)
            if emoji and eid and (getattr(s, 'is_animated', False) or getattr(s, 'is_video', False)):
                pacote.setdefault(_sem_fe0f(emoji), str(eid))
    return pacote, nomes
