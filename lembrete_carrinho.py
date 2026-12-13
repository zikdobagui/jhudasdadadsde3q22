"""Lembrete de compra nao finalizada ("Voce esqueceu de finalizar sua compra!").

Quando o cliente abre um produto e nao compra, depois de alguns minutos o bot
envia um lembrete com o produto que ele estava vendo e botoes coloridos com
emoji animado (icon_custom_emoji_id):

    [ FINALIZAR: <produto> ]          -> verde, abre a compra do produto
    [ Ver mais produtos ] [ Suporte ] -> azul

Regras:
  * so o ULTIMO produto visto conta (ver outro produto substitui o lembrete);
  * se o cliente comprar qualquer coisa, o lembrete e cancelado;
  * no maximo 1 lembrete do mesmo produto por cliente a cada 24h;
  * se o produto esgotar, o lembrete nao e enviado;
  * a contagem "X pessoas viram esse produto" e REAL (clientes diferentes que
    abriram o produto nas ultimas 24h) e so aparece com 2 pessoas ou mais.

Configuracao opcional em settings/credenciais.json:
    "lembrete_carrinho": {"ativo": true, "minutos": 5}
"""
import html
import json
import os
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ESTADO_PATH = os.path.join(BASE_DIR, 'database', 'lembretes_carrinho.json')
CRED_PATH = os.path.join(BASE_DIR, 'settings', 'credenciais.json')

MINUTOS_PADRAO = 5
JANELA_VISUALIZACOES = 24 * 3600
INTERVALO_REPETICAO = 24 * 3600
INTERVALO_VERIFICACAO = 30

# Emojis animados (mesmos IDs ja usados nos menus do bot).
EMOJI_CATALOGO = '5229064374403998351'
EMOJI_SUPORTE = '5443038326535759644'
EMOJI_CARRINHO = '5350486389806868244'

_lock = threading.RLock()
_estado = {'pendentes': {}, 'enviados': {}, 'visualizacoes': {}}
_ctx = {}
_iniciado = False


def _log(texto):
    print(f'[LEMBRETE] {texto}', flush=True)


def _config():
    try:
        with open(CRED_PATH, 'r', encoding='utf-8-sig') as arquivo:
            cfg = json.load(arquivo).get('lembrete_carrinho') or {}
    except Exception:
        cfg = {}
    ativo = cfg.get('ativo', True) not in (False, 'false', '0', 0, 'nao', 'não')
    try:
        minutos = max(1, int(float(cfg.get('minutos', MINUTOS_PADRAO))))
    except (TypeError, ValueError):
        minutos = MINUTOS_PADRAO
    return ativo, minutos


def _carregar():
    global _estado
    try:
        with open(ESTADO_PATH, 'r', encoding='utf-8') as arquivo:
            dados = json.load(arquivo)
        if isinstance(dados, dict):
            for chave in ('pendentes', 'enviados', 'visualizacoes'):
                if not isinstance(dados.get(chave), dict):
                    dados[chave] = {}
            _estado = dados
    except FileNotFoundError:
        pass
    except Exception as erro:
        _log(f'Nao foi possivel ler o estado salvo: {erro}')


def _salvar():
    try:
        os.makedirs(os.path.dirname(ESTADO_PATH), exist_ok=True)
        temporario = ESTADO_PATH + '.tmp'
        with open(temporario, 'w', encoding='utf-8') as arquivo:
            json.dump(_estado, arquivo, ensure_ascii=False)
        os.replace(temporario, ESTADO_PATH)
    except Exception as erro:
        _log(f'Nao foi possivel salvar o estado: {erro}')


def _limpar_antigos(agora):
    limite = agora - JANELA_VISUALIZACOES
    for servico in list(_estado['visualizacoes']):
        vistos = {uid: ts for uid, ts in _estado['visualizacoes'][servico].items() if ts >= limite}
        if vistos:
            _estado['visualizacoes'][servico] = vistos
        else:
            del _estado['visualizacoes'][servico]
    limite_envio = agora - INTERVALO_REPETICAO
    _estado['enviados'] = {k: ts for k, ts in _estado['enviados'].items() if ts >= limite_envio}


def registrar_visualizacao(user_id, servico):
    """Chamado quando o cliente abre a tela de um produto."""
    if not user_id or not servico:
        return
    ativo, minutos = _config()
    agora = time.time()
    uid = str(user_id)
    servico = str(servico)
    with _lock:
        _estado['visualizacoes'].setdefault(servico, {})[uid] = agora
        if ativo:
            _estado['pendentes'][uid] = {'servico': servico, 'enviar_em': agora + minutos * 60}
        _salvar()


def cancelar(user_id):
    """Chamado quando o cliente conclui uma compra."""
    uid = str(user_id)
    with _lock:
        if _estado['pendentes'].pop(uid, None) is not None:
            _salvar()


def pessoas_vendo(servico):
    agora = time.time()
    with _lock:
        vistos = _estado['visualizacoes'].get(str(servico), {})
        return sum(1 for ts in vistos.values() if ts >= agora - JANELA_VISUALIZACOES)


def montar_texto(servico):
    nome = html.escape(str(servico))
    texto = (
        '🛍️ <b>Você esqueceu de finalizar sua compra!</b> 🛍️\n\n'
        'Vi que você estava de olho em:\n'
        f'🖥️ <b>{nome}</b>\n\n'
    )
    pessoas = pessoas_vendo(servico)
    if pessoas >= 2:
        texto += f'🔥 <b>{pessoas} pessoas</b> viram esse produto nas últimas 24h — garanta o seu antes que acabe!'
    else:
        texto += '🔥 Garanta o seu antes que o estoque acabe!'
    return texto


def montar_botoes(servico):
    g = _ctx
    InlineKeyboardButton = g['InlineKeyboardButton']
    InlineKeyboardMarkup = g['InlineKeyboardMarkup']

    finalizar = InlineKeyboardButton(
        f'FINALIZAR: {servico}',
        callback_data=g['service_callback_data']('comprar', servico),
    )
    try:
        emoji_servico = g['streaming_emoji_id_for_service'](servico)
    except Exception:
        emoji_servico = None
    finalizar.icon_custom_emoji_id = emoji_servico or EMOJI_CARRINHO
    finalizar.style = 'success'

    ver_mais = InlineKeyboardButton('Ver mais produtos', callback_data='servicos')
    ver_mais.icon_custom_emoji_id = EMOJI_CATALOGO
    ver_mais.style = 'primary'

    linha = [ver_mais]
    try:
        link = str(g['api'].CredentialsChange.SuporteInfo.link_suporte() or '').strip()
    except Exception:
        link = ''
    if link.startswith(('http://', 'https://', 'tg://')):
        suporte = InlineKeyboardButton('Suporte', url=link)
        suporte.icon_custom_emoji_id = EMOJI_SUPORTE
        suporte.style = 'primary'
        linha.append(suporte)

    return InlineKeyboardMarkup([[finalizar], linha])


def _servico_disponivel(servico):
    try:
        alvo = str(servico).strip().casefold()
        return any(str(a.get('nome', '')).strip().casefold() == alvo
                   for a in _ctx['api'].ControleLogins.pegar_servicos())
    except Exception:
        return True


def _enviar(uid, servico):
    bot = _ctx['bot']
    try:
        bot.send_message(int(uid), montar_texto(servico), parse_mode='HTML',
                         reply_markup=montar_botoes(servico))
        _log(f'Lembrete enviado para {uid}: {servico}')
        return True
    except Exception as erro:
        _log(f'Falha ao enviar lembrete para {uid}: {erro}')
        texto = str(erro).lower()
        # Cliente bloqueou o bot ou conta apagada: nao tenta de novo.
        return 'blocked' in texto or 'deactivated' in texto or 'chat not found' in texto


def _verificar():
    ativo, _ = _config()
    agora = time.time()
    with _lock:
        _limpar_antigos(agora)
        vencidos = [(uid, p['servico']) for uid, p in _estado['pendentes'].items()
                    if p.get('enviar_em', 0) <= agora]
    for uid, servico in vencidos:
        chave = f'{uid}|{servico}'
        with _lock:
            atual = _estado['pendentes'].get(uid)
            if not atual or atual.get('servico') != servico:
                continue
            ja_enviado = chave in _estado['enviados']
        concluido = True
        if ativo and not ja_enviado and _servico_disponivel(servico):
            concluido = _enviar(uid, servico)
        with _lock:
            atual = _estado['pendentes'].get(uid)
            if concluido and atual and atual.get('servico') == servico:
                del _estado['pendentes'][uid]
                if ativo and not ja_enviado:
                    _estado['enviados'][chave] = agora
            elif atual and atual.get('servico') == servico:
                atual['enviar_em'] = agora + 300  # erro temporario: tenta em 5 min
            _salvar()


def _loop():
    while True:
        try:
            _verificar()
        except Exception as erro:
            _log(f'Erro no verificador: {erro}')
        time.sleep(INTERVALO_VERIFICACAO)


def iniciar(globais):
    """Recebe os globals() do bot.py e inicia o verificador em segundo plano."""
    global _iniciado
    _ctx.update({chave: globais[chave] for chave in (
        'bot', 'api', 'InlineKeyboardButton', 'InlineKeyboardMarkup',
        'service_callback_data', 'streaming_emoji_id_for_service')})
    with _lock:
        _carregar()
    if not _iniciado:
        _iniciado = True
        threading.Thread(target=_loop, name='lembrete-carrinho', daemon=True).start()
        ativo, minutos = _config()
        _log(f'Lembrete de compra iniciado ({"ativo" if ativo else "desativado"}, {minutos} min).')
