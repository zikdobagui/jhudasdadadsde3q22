"""Diagnostico e recuperacao automatica da conexao com a API do Telegram.

Quando o servidor recebe 502/503/504 ou erros de conexao do Telegram, este modulo:
  1. repete a chamada com uma conexao nova (falhas rapidas e passageiras);
  2. troca automaticamente de rota apos falhas seguidas:
       - padrao (IPv4 + IPv6)
       - somente IPv4 (resolve rotas IPv6 quebradas no datacenter)
       - proxy (se configurado)
       - servidor de API alternativo (se configurado)
  3. na inicializacao, faz um diagnostico completo e mostra a causa provavel no log.

Configuracoes opcionais (em settings/credenciais.json ou variaveis de ambiente):
  "telegram_forcar_ipv4": true            | TELEGRAM_FORCAR_IPV4=1
  "telegram_proxy": "http://user:senha@host:porta"  ou  "socks5://host:porta"
                                          | TELEGRAM_PROXY=...
  "telegram_api_url": "https://seu-servidor-bot-api.com"
                                          | TELEGRAM_API_URL=...
"""
import json
import os
import socket
import threading
import time

import requests
import urllib3.util.connection as _urllib3_conn
from telebot import apihelper

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CRED_FILE = os.path.join(BASE_DIR, 'settings', 'credenciais.json')
API_PADRAO = 'https://api.telegram.org'
STATUS_GATEWAY = (502, 503, 504)
FALHAS_PARA_TROCAR_ROTA = 5
INTERVALO_MIN_TROCA = 45

_GAI_ORIGINAL = _urllib3_conn.allowed_gai_family
_lock = threading.RLock()
_local = threading.local()
_geracao_sessao = 0
_rotas = []
_indice_rota = 0
_falhas_seguidas = 0
_ultima_troca = 0.0
_token = ''


def _log(texto):
    print(f'[TELEGRAM-REDE] {texto}', flush=True)


def _ler_config():
    try:
        with open(CRED_FILE, 'r', encoding='utf-8-sig') as arquivo:
            dados = json.load(arquivo)
    except Exception:
        dados = {}

    def pegar(chave, env):
        valor = os.environ.get(env)
        if valor is None:
            valor = dados.get(chave)
        return str(valor).strip() if valor not in (None, '') else ''

    return {
        'api_url': pegar('telegram_api_url', 'TELEGRAM_API_URL').rstrip('/'),
        'proxy': pegar('telegram_proxy', 'TELEGRAM_PROXY'),
        'forcar_ipv4': pegar('telegram_forcar_ipv4', 'TELEGRAM_FORCAR_IPV4').lower() in ('1', 'true', 'sim', 'yes'),
    }


def _montar_rotas(cfg):
    rotas = [
        {'nome': 'padrao (IPv4+IPv6)', 'base': API_PADRAO, 'ipv4': False, 'proxy': ''},
        {'nome': 'somente IPv4', 'base': API_PADRAO, 'ipv4': True, 'proxy': ''},
    ]
    if cfg['forcar_ipv4']:
        rotas.reverse()
    rotas.append({'nome': 'IPv4 direto (sem proxy do ambiente)', 'base': API_PADRAO,
                  'ipv4': True, 'proxy': '', 'trust_env': False})
    if cfg['proxy']:
        rotas.append({'nome': 'proxy configurado', 'base': API_PADRAO, 'ipv4': False, 'proxy': cfg['proxy']})
    if cfg['api_url'] and cfg['api_url'] != API_PADRAO:
        rotas.append({'nome': 'API alternativa configurada', 'base': cfg['api_url'], 'ipv4': False, 'proxy': cfg['proxy']})
    return rotas


def _ocultar(texto):
    texto = str(texto)
    if _token:
        texto = texto.replace(_token, _token.split(':')[0] + ':***')
    return texto


def _resetar_sessao():
    global _geracao_sessao
    with _lock:
        _geracao_sessao += 1


def _sessao():
    sessao = getattr(_local, 'sessao', None)
    if sessao is None or getattr(_local, 'geracao', -1) != _geracao_sessao:
        if sessao is not None:
            try:
                sessao.close()
            except Exception:
                pass
        sessao = requests.Session()
        rota = _rota_atual() or {}
        sessao.trust_env = rota.get('trust_env', True)
        _local.sessao = sessao
        _local.geracao = _geracao_sessao
    return sessao


def _aplicar_rota(rota):
    if rota['ipv4']:
        _urllib3_conn.allowed_gai_family = lambda: socket.AF_INET
    else:
        _urllib3_conn.allowed_gai_family = _GAI_ORIGINAL
    if rota['base'] == API_PADRAO:
        apihelper.API_URL = None
        apihelper.FILE_URL = None
    else:
        apihelper.API_URL = rota['base'] + '/bot{0}/{1}'
        apihelper.FILE_URL = rota['base'] + '/file/bot{0}/{1}'
    _resetar_sessao()


def _rota_atual():
    return _rotas[_indice_rota] if _rotas else None


def _proxies_rota():
    rota = _rota_atual()
    if rota and rota['proxy']:
        return {'http': rota['proxy'], 'https': rota['proxy']}
    return None


def _registrar_resultado(sucesso):
    global _falhas_seguidas, _indice_rota, _ultima_troca
    with _lock:
        if sucesso:
            _falhas_seguidas = 0
            return
        _falhas_seguidas += 1
        agora = time.time()
        if (len(_rotas) > 1 and _falhas_seguidas >= FALHAS_PARA_TROCAR_ROTA
                and agora - _ultima_troca >= INTERVALO_MIN_TROCA):
            anterior = _rotas[_indice_rota]['nome']
            _indice_rota = (_indice_rota + 1) % len(_rotas)
            _ultima_troca = agora
            _falhas_seguidas = 0
            _aplicar_rota(_rotas[_indice_rota])
            _log(f'Muitas falhas seguidas na rota "{anterior}". Trocando para "{_rotas[_indice_rota]["nome"]}".')


def _enviar(method, url, params=None, files=None, timeout=None, proxies=None):
    """Substitui o envio do telebot: nova conexao + repeticao em 502/503/504."""
    tentativas = 1 if files else 3
    proxies = proxies or _proxies_rota()
    for tentativa in range(tentativas):
        ultima = tentativa == tentativas - 1
        try:
            resposta = _sessao().request(method, url, params=params, files=files,
                                         timeout=timeout, proxies=proxies)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            _resetar_sessao()
            if ultima:
                _registrar_resultado(False)
                raise
            time.sleep(1 + tentativa)
            continue
        if resposta.status_code in STATUS_GATEWAY:
            _resetar_sessao()
            if not ultima:
                time.sleep(1 + tentativa)
                continue
            _registrar_resultado(False)
            return resposta
        _registrar_resultado(True)
        return resposta


def _testar_rota(rota, timeout=10):
    """Retorna (status_http, descricao) chamando getMe pela rota informada."""
    gai_anterior = _urllib3_conn.allowed_gai_family
    try:
        _urllib3_conn.allowed_gai_family = (lambda: socket.AF_INET) if rota['ipv4'] else _GAI_ORIGINAL
        proxies = {'http': rota['proxy'], 'https': rota['proxy']} if rota['proxy'] else None
        with requests.Session() as sessao:
            sessao.trust_env = rota.get('trust_env', True)
            inicio = time.time()
            resposta = sessao.get(f"{rota['base']}/bot{_token}/getMe", timeout=timeout, proxies=proxies)
            ms = int((time.time() - inicio) * 1000)
        try:
            corpo = resposta.json()
        except ValueError:
            corpo = {}
        if resposta.status_code == 200 and corpo.get('ok'):
            return 200, f"OK em {ms}ms (bot @{corpo['result'].get('username')})"
        descricao = corpo.get('description') or resposta.text[:120]
        return resposta.status_code, f'HTTP {resposta.status_code}: {descricao} ({ms}ms)'
    except Exception as erro:
        return 0, f'{type(erro).__name__}: {_ocultar(erro)[:160]}'
    finally:
        _urllib3_conn.allowed_gai_family = gai_anterior


def _diagnostico_dns():
    try:
        infos = socket.getaddrinfo('api.telegram.org', 443, proto=socket.IPPROTO_TCP)
        v4 = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET})
        v6 = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET6})
        _log(f'DNS api.telegram.org -> IPv4: {v4 or "nenhum"} | IPv6: {v6 or "nenhum"}')
    except Exception as erro:
        _log(f'DNS FALHOU para api.telegram.org: {erro}. O servidor nao consegue resolver o Telegram.')


def diagnosticar():
    """Testa todas as rotas, escolhe a primeira que funciona e explica o problema se nenhuma funcionar."""
    global _indice_rota, _falhas_seguidas
    _diagnostico_dns()
    if os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy'):
        _log('Aviso: a variavel HTTPS_PROXY esta definida no servidor; ela pode estar interferindo.')

    resultados = []
    for indice, rota in enumerate(_rotas):
        status, descricao = _testar_rota(rota)
        resultados.append(status)
        _log(f'Rota "{rota["nome"]}": {descricao}')
        if status == 200:
            with _lock:
                _indice_rota = indice
                _falhas_seguidas = 0
                _aplicar_rota(rota)
            _log(f'Usando a rota "{rota["nome"]}".')
            return True
        if status in (401, 404):
            _log('TOKEN INVALIDO: o Telegram recusou o token em settings/credenciais.json ("api-bot"). '
                 'Gere um token novo no @BotFather e atualize o arquivo no servidor.')
            return False

    with _lock:
        _indice_rota = 0
        _aplicar_rota(_rotas[0])
    if all(s in STATUS_GATEWAY for s in resultados):
        _log('O Telegram responde 502/503/504 para ESTE servidor em todas as rotas. '
             'O bot continua tentando sozinho. Solucoes: (1) configure "telegram_proxy" ou '
             '"telegram_api_url" em settings/credenciais.json; (2) abra um chamado no suporte da '
             'Square Cloud informando "api.telegram.org retorna 502 Bad Gateway"; '
             '(3) confira se o token do servidor e o mesmo que funciona no seu PC.')
    elif all(s == 0 for s in resultados):
        _log('Nenhuma rota conseguiu conectar ao Telegram (rede/DNS/firewall do servidor). '
             'O bot continua tentando sozinho. Configure "telegram_proxy" ou contate o suporte da hospedagem.')
    else:
        _log('O Telegram nao respondeu corretamente. O bot continua tentando sozinho.')
    return False


def instalar(token):
    """Ativa o envio resiliente no telebot e executa o diagnostico inicial."""
    global _token, _rotas
    _token = str(token or '').strip()
    _rotas = _montar_rotas(_ler_config())
    apihelper.CUSTOM_REQUEST_SENDER = _enviar
    _log('Conexao resiliente ativada (rotas: ' + ', '.join(r['nome'] for r in _rotas) + ').')
    try:
        return diagnosticar()
    except Exception as erro:
        _log(f'Falha no diagnostico inicial: {_ocultar(erro)}')
        return False


def status_atual():
    rota = _rota_atual()
    return {'rota': rota['nome'] if rota else None, 'falhas_seguidas': _falhas_seguidas}
