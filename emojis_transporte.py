"""Premiumiza a saída do Telegram em um único ponto, antes da requisição HTTP.

Não altera callback_data, URLs, credenciais em code/pre nem o texto de respostas
do usuário. Emojis sem equivalente cadastrado usam o ícone premium padrão.
"""
import copy
import html
import json
import re
from functools import wraps

import emoji
import emojis_premium as catalogo

PADRAO_ID = '5370784581341422520'
_TAG = re.compile(r'(<[^>]*>)')
_PROTEGIDOS = {'code', 'pre', 'tg-emoji'}
_ENVIOS = {
    'sendMessage', 'editMessageText', 'sendPhoto', 'sendVideo', 'sendAnimation',
    'sendDocument', 'sendAudio', 'sendVoice', 'editMessageCaption', 'copyMessage',
    'sendMediaGroup', 'editMessageMedia', 'editMessageReplyMarkup',
    'answerInlineQuery',
}


def _id(emoji_texto):
    mapa = catalogo.mapa()
    return mapa.get(catalogo._sem_fe0f(emoji_texto)) or mapa.get('⭐') or PADRAO_ID


def _utf16(texto):
    return len(texto.encode('utf-16-le')) // 2


def _html(texto):
    """Preserva markup e emojis já premium; não altera atributos nem códigos."""
    saida, protegidos = [], []
    feitos = len(re.findall(r'<tg-emoji\b', texto, re.I))
    for parte in _TAG.split(texto):
        if parte.startswith('<') and parte.endswith('>'):
            tag = re.match(r'<(/?)\s*([\w-]+)', parte)
            if tag and tag[2].lower() in _PROTEGIDOS:
                nome = tag[2].lower()
                if tag[1]:
                    if protegidos and protegidos[-1] == nome:
                        protegidos.pop()
                else:
                    protegidos.append(nome)
            saida.append(parte)
            continue
        if protegidos:
            saida.append(parte)
            continue
        # Entidades numéricas HTML também podem representar emojis.
        partes = re.split(r'((?:&#(?:x[0-9a-fA-F]+|\d+);)+)', parte)
        parte = ''.join(html.unescape(p) if p.startswith('&#') and emoji.is_emoji(html.unescape(p))
                        else p for p in partes)
        pos = 0
        for item in emoji.emoji_list(parte):
            if feitos >= catalogo.MAX_POR_MENSAGEM:
                break
            inicio, fim = item['match_start'], item['match_end']
            saida.append(parte[pos:inicio])
            saida.append(f'<tg-emoji emoji-id="{_id(item["emoji"])}">{item["emoji"]}</tg-emoji>')
            feitos += 1
            pos = fim
        saida.append(parte[pos:])
    return ''.join(saida)


def _entidades(texto, entidades):
    """Acrescenta entidades premium sem mudar texto nem offsets UTF-16 existentes."""
    entidades = copy.deepcopy(entidades or [])
    protegidos = [(e['offset'], e['offset'] + e['length']) for e in entidades
                  if e.get('type') in ('custom_emoji', 'code', 'pre', 'url', 'email')]
    feitos = sum(e.get('type') == 'custom_emoji' for e in entidades)
    for item in emoji.emoji_list(texto):
        if feitos >= catalogo.MAX_POR_MENSAGEM:
            break
        inicio = _utf16(texto[:item['match_start']])
        comprimento = _utf16(item['emoji'])
        if any(inicio < fim and inicio + comprimento > comeco for comeco, fim in protegidos):
            continue
        entidades.append({'type': 'custom_emoji', 'offset': inicio, 'length': comprimento,
                          'custom_emoji_id': _id(item['emoji'])})
        feitos += 1
    return sorted(entidades, key=lambda e: (e['offset'], -e['length']))


def _markdown_legado(texto):
    """Converte os elementos suportados pelo Markdown legado para HTML seguro."""
    tokens = re.compile(r'```(?:(\w+)\n)?(.*?)```|`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)|\*([^*]+)\*|_([^_]+)_|\\(.)', re.S)
    saida, pos = [], 0
    for m in tokens.finditer(texto):
        saida.append(html.escape(texto[pos:m.start()], quote=False))
        lingua, pre, code, rotulo, url, negrito, italico, escapado = m.groups()
        if pre is not None:
            atributo = f' class="language-{html.escape(lingua, quote=True)}"' if lingua else ''
            valor = f'<pre><code{atributo}>{html.escape(pre)}</code></pre>'
        elif code is not None:
            valor = '<code>' + html.escape(code) + '</code>'
        elif rotulo is not None:
            valor = '<a href="' + html.escape(url, quote=True) + '">' + html.escape(rotulo) + '</a>'
        elif negrito is not None:
            valor = '<b>' + html.escape(negrito) + '</b>'
        elif italico is not None:
            valor = '<i>' + html.escape(italico) + '</i>'
        else:
            valor = html.escape(escapado, quote=False)
        saida.append(valor)
        pos = m.end()
    saida.append(html.escape(texto[pos:], quote=False))
    return ''.join(saida)


def _markdown_v2(texto):
    # Protege código, destinos de links e emojis customizados já presentes.
    tokens = re.compile(r'```.*?```|`(?:\\.|[^`])*`|!\[(?:\\.|[^\]])*\]\(tg://emoji\?id=\d+\)|\]\((?:\\.|[^)])*\)|\\.', re.S)
    saida, pos, feitos = [], 0, 0
    def converter(parte):
        nonlocal feitos
        segmentos, cursor = [], 0
        for item in emoji.emoji_list(parte):
            if feitos >= catalogo.MAX_POR_MENSAGEM:
                break
            segmentos.extend((parte[cursor:item['match_start']],
                              f'![{item["emoji"]}](tg://emoji?id={_id(item["emoji"])})'))
            cursor = item['match_end']
            feitos += 1
        segmentos.append(parte[cursor:])
        return ''.join(segmentos)
    for m in tokens.finditer(texto):
        saida.extend((converter(texto[pos:m.start()]), m[0]))
        pos = m.end()
    saida.append(converter(texto[pos:]))
    return ''.join(saida)


def _texto(obj, campo, campo_entidades):
    texto = obj.get(campo)
    if not isinstance(texto, str) or not emoji.emoji_list(html.unescape(texto)):
        return
    entidades = obj.get(campo_entidades)
    serializadas = isinstance(entidades, str)
    if serializadas:
        entidades = json.loads(entidades)
    modo = str(obj.get('parse_mode') or '').lower()
    if entidades or not modo:
        novas = _entidades(texto, entidades)
        if novas:
            obj[campo_entidades] = json.dumps(novas, ensure_ascii=False) if serializadas else novas
            obj.pop('parse_mode', None)
    elif modo == 'html':
        obj[campo] = _html(texto)
    elif modo == 'markdown':
        obj[campo] = _html(_markdown_legado(texto))
        obj['parse_mode'] = 'HTML'
    elif modo == 'markdownv2':
        obj[campo] = _markdown_v2(texto)


def _botao(botao):
    texto = botao.get('text')
    if not isinstance(texto, str):
        return
    # O Bot API permite um único ícone por botão, fora do rótulo textual.
    tags = list(re.finditer(r'<tg-emoji\s+emoji-id=["\'](\d+)["\']>.*?</tg-emoji>', texto, re.S | re.I))
    emojis = emoji.emoji_list(texto)
    if not tags and not emojis:
        return
    if not botao.get('icon_custom_emoji_id'):
        botao['icon_custom_emoji_id'] = tags[0][1] if tags else _id(emojis[0]['emoji'])
    limpo = re.sub(r'<tg-emoji\b[^>]*>.*?</tg-emoji>', '', texto, flags=re.S | re.I)
    for item in reversed(emoji.emoji_list(limpo)):
        limpo = limpo[:item['match_start']] + limpo[item['match_end']:]
    # Botão contendo apenas emoji precisa manter um rótulo não vazio.
    botao['text'] = ' '.join(limpo.split()) or '·'


def _markup(obj):
    for chave in ('reply_markup',):
        if chave not in obj:
            continue
        serializado = isinstance(obj[chave], str)
        markup = json.loads(obj[chave]) if serializado else copy.deepcopy(obj[chave])
        if not isinstance(markup, dict):
            continue
        for tipo in ('inline_keyboard', 'keyboard'):
            for linha in markup.get(tipo, []):
                for i, botao in enumerate(linha):
                    if isinstance(botao, str):
                        botao = linha[i] = {'text': botao}
                    if isinstance(botao, dict):
                        _botao(botao)
        obj[chave] = json.dumps(markup, ensure_ascii=False) if serializado else markup


def preparar_payload(metodo, params):
    if metodo not in _ENVIOS or not params:
        return params
    obj = copy.deepcopy(params)
    _texto(obj, 'text', 'entities')
    _texto(obj, 'caption', 'caption_entities')
    _markup(obj)
    for chave in ('media', 'results'):
        if chave not in obj:
            continue
        serializado = isinstance(obj[chave], str)
        valor = json.loads(obj[chave]) if serializado else obj[chave]
        for item in valor if isinstance(valor, list) else [valor]:
            if not isinstance(item, dict):
                continue
            _texto(item, 'caption', 'caption_entities')
            conteudo = item.get('input_message_content')
            if isinstance(conteudo, dict):
                _texto(conteudo, 'message_text', 'entities')
            _markup(item)
        obj[chave] = json.dumps(valor, ensure_ascii=False) if serializado else valor
    # apihelper entrega campos complexos JSON serializados ao requests.
    for chave in ('entities', 'caption_entities'):
        if isinstance(obj.get(chave), list):
            obj[chave] = json.dumps(obj[chave], ensure_ascii=False)
    return obj


def instalar():
    from telebot import apihelper
    original = apihelper._make_request
    if getattr(original, '_emojis_globais', False) is True:
        return
    @wraps(original)
    def enviar(token, method_name, method='get', params=None, files=None):
        return original(token, method_name, method=method,
                        params=preparar_payload(method_name, params), files=files)
    enviar._emojis_globais = True
    apihelper._make_request = enviar


def carregar_pacotes_em_background(bot, forcar=False):
    """Importa somente variantes animadas dos pacotes já conhecidos, sem atrasar /start."""
    import threading
    import time
    def carregar():
        try:
            dados = catalogo._ler_json(catalogo.ARQ)
            if not forcar and time.time() - float(dados.get('atualizado_em') or 0) < 86400:
                return
            ids = list(dict.fromkeys(catalogo.mapa().values()))
            pacote, nomes = catalogo.importar_pacotes(bot, ids)
            if pacote:
                catalogo.salvar({}, pacote=pacote, nomes_pacotes=nomes)
                with catalogo._lock:
                    dados = catalogo._ler_json(catalogo.ARQ)
                    dados['atualizado_em'] = time.time()
                    catalogo._gravar(dados)
        except Exception as erro:
            print(f'[EMOJIS] Consulta dos pacotes indisponível: {type(erro).__name__}', flush=True)
    threading.Thread(target=carregar, name='emojis-premium', daemon=True).start()
