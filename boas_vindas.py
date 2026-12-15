"""Aviso de novo cliente no canal de referências, com foto, dados e emojis premium.

A configuração fica em settings/credenciais.json -> "boas_vindas":
    {"ativo": bool, "canal": "-100...", "texto": "...", "foto": bool, "emojis": {"🎉": "5368..."}}
No bot filho ela vem do painel do Bot Pai (o gerenciador grava essa chave).
"""
import html
import json
import re
import threading

TEXTO_PADRAO = (
    '🎉 <b>Novo cliente na {loja}!</b>\n\n'
    '<blockquote>👤 <b>Nome:</b> {nome}\n'
    '🔗 <b>Usuário:</b> {username}\n'
    '🆔 <b>ID:</b> <code>{id}</code></blockquote>\n\n'
    '💬 Seja muito bem-vindo(a)! Aproveite nossas ofertas ⭐'
)

# Emojis comuns -> emoji premium (IDs já usados pelo bot principal). O painel pode
# acrescentar ou trocar qualquer um ("emojis" na configuração).
EMOJIS_PADRAO = {
    '✅': '5350486389806868244', '🌐': '5447410659077661506', '⚠️': '5447644880824181073',
    '🛒': '5229064374403998351', '🛍': '5229064374403998351', '👀': '5210956306952758910',
    '⭐': '5370784581341422520', '💠': '5456140674028019486', '👤': '5352825278672412291',
    '💬': '5443038326535759644', '📜': '5440660757194744323', '🎮': '5350710934992069206',
    '🎬': '5350693961281314631', '📦': '5231200819986047254', '❌': '5210952531676504517',
    '🆘': '5307746710682869587', '📄': '5316825511337408327', '🗓': '5274055917766202507',
}

LEGENDA_MAX = 1024
_SEM_ID = re.compile(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', re.S)


def configuracao(caminho='settings/credenciais.json'):
    try:
        with open(caminho, encoding='utf-8-sig') as f:
            cfg = json.load(f).get('boas_vindas') or {}
    except Exception:
        return None
    if not isinstance(cfg, dict) or not cfg.get('ativo') or not re.fullmatch(r'-?\d{5,16}', str(cfg.get('canal') or '')):
        return None
    return cfg


def _sem_fe0f(texto):
    return texto.replace('️', '')


def premiumizar(texto, emojis=None):
    """Troca emojis comuns por <tg-emoji> fora de tags, de <code>/<pre> e de tg-emoji já existentes."""
    mapa = {}
    for emoji, emoji_id in {**EMOJIS_PADRAO, **(emojis or {})}.items():
        emoji_id = str(emoji_id or '').strip()
        if emoji and re.fullmatch(r'\d{5,25}', emoji_id):
            mapa[_sem_fe0f(str(emoji))] = emoji_id
    if not mapa:
        return texto
    padrao = re.compile('(' + '|'.join(re.escape(k) + '️?' for k in sorted(mapa, key=len, reverse=True)) + ')')
    saida, bloqueio = [], 0
    for parte in re.split(r'(<[^>]+>)', texto):
        if parte.startswith('<') and parte.endswith('>'):
            nome = re.match(r'</?\s*([a-zA-Z-]+)', parte)
            nome = nome.group(1).lower() if nome else ''
            if nome in ('code', 'pre', 'tg-emoji'):
                bloqueio += -1 if parte.startswith('</') else 1
                bloqueio = max(bloqueio, 0)
            saida.append(parte)
        elif bloqueio:
            saida.append(parte)
        else:
            saida.append(padrao.sub(lambda m: f'<tg-emoji emoji-id="{mapa[_sem_fe0f(m.group(1))]}">{m.group(1)}</tg-emoji>', parte))
    return ''.join(saida)


def montar(cfg, usuario, loja):
    """Texto final (HTML do Telegram) para um usuário novo."""
    texto = str(cfg.get('texto') or '').strip() or TEXTO_PADRAO
    nome = ' '.join(p for p in (getattr(usuario, 'first_name', '') or '', getattr(usuario, 'last_name', '') or '') if p).strip()
    username = getattr(usuario, 'username', None)
    valores = {'nome': html.escape(nome or 'Cliente'), 'username': html.escape('@' + username) if username else 'sem usuário',
               'id': str(int(usuario.id)), 'loja': html.escape(str(loja or 'nossa loja'))}
    texto = re.sub(r'\{(nome|username|id|loja)\}', lambda m: valores[m.group(1)], texto)
    return premiumizar(texto, cfg.get('emojis') if isinstance(cfg.get('emojis'), dict) else None)


def _tamanho_visivel(texto):
    return len(html.unescape(re.sub(r'<[^>]+>', '', texto)))


def _enviar(bot, cfg, usuario, loja):
    canal = int(cfg['canal'])
    texto = montar(cfg, usuario, loja)
    foto = None
    if cfg.get('foto', True) and _tamanho_visivel(texto) <= LEGENDA_MAX:
        try:
            fotos = bot.get_user_profile_photos(usuario.id, limit=1)
            if fotos.total_count and fotos.photos:
                foto = fotos.photos[0][-1].file_id
        except Exception:
            foto = None
    for tentativa in (texto, _SEM_ID.sub(r'\1', texto)):  # sem premium, se o Telegram recusar
        try:
            if foto:
                bot.send_photo(canal, foto, caption=tentativa, parse_mode='HTML')
            else:
                bot.send_message(canal, tentativa, parse_mode='HTML', disable_web_page_preview=True)
            return True
        except Exception as erro:
            ultimo = erro
    print(f'[BOAS-VINDAS] Aviso de novo cliente nao enviado ({type(ultimo).__name__}). '
          'Confira se o bot e administrador do canal.', flush=True)
    return False


def notificar(bot, usuario, loja):
    """Chamado quando um usuário novo dá /start. Não trava o /start: envia em segundo plano."""
    cfg = configuracao()
    if not cfg or getattr(usuario, 'is_bot', False):
        return False
    threading.Thread(target=_enviar, args=(bot, cfg, usuario, loja), daemon=True).start()
    return True


def emojis_da_mensagem(message):
    """{emoji: id} dos emojis premium de uma mensagem, na ordem em que aparecem."""
    texto = message.text or message.caption or ''
    entidades = message.entities or message.caption_entities or []
    utf16 = texto.encode('utf-16-le')
    emojis = {}
    for ent in entidades:
        if ent.type == 'custom_emoji' and getattr(ent, 'custom_emoji_id', None):
            emoji = utf16[ent.offset * 2:(ent.offset + ent.length) * 2].decode('utf-16-le', errors='ignore')
            if emoji:
                emojis[emoji] = str(ent.custom_emoji_id)
    return emojis


def so_emojis_premium(message):
    """True se a mensagem tem só emojis premium (sem outro texto)."""
    texto = message.text or ''
    entidades = [e for e in (message.entities or []) if e.type == 'custom_emoji']
    if not entidades or texto.startswith('/'):
        return False
    utf16 = bytearray(texto.encode('utf-16-le'))
    for ent in entidades:
        utf16[ent.offset * 2:(ent.offset + ent.length) * 2] = b' \x00' * ent.length
    return not utf16.decode('utf-16-le', errors='ignore').strip()


def salvar_local(emojis, caminho='settings/credenciais.json'):
    """Bot principal: grava o mapa direto em settings/credenciais.json."""
    with open(caminho, encoding='utf-8-sig') as f:
        dados = json.load(f)
    cfg = dados.get('boas_vindas') if isinstance(dados.get('boas_vindas'), dict) else {}
    cfg['emojis'] = {**(cfg.get('emojis') or {}), **emojis}
    dados['boas_vindas'] = cfg
    temp = caminho + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        json.dump(dados, f, indent=4, ensure_ascii=False)
    import os
    os.replace(temp, caminho)
    return len(cfg['emojis'])


def ids_da_mensagem(message):
    """Linhas 'emoji = id' dos emojis premium de uma mensagem (comando /emojiid)."""
    texto = message.text or message.caption or ''
    entidades = message.entities or message.caption_entities or []
    utf16 = texto.encode('utf-16-le')
    linhas = []
    for ent in entidades:
        if ent.type == 'custom_emoji' and getattr(ent, 'custom_emoji_id', None):
            emoji = utf16[ent.offset * 2:(ent.offset + ent.length) * 2].decode('utf-16-le', errors='ignore')
            linha = f'{emoji} = {ent.custom_emoji_id}'
            if linha not in linhas:
                linhas.append(linha)
    return linhas
