"""Hospeda bots licenciados. python bot_pai/gerenciador.py --config caminho.json"""
import argparse
import ast
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import signal
import time
import tempfile
import zipfile
from urllib.parse import urlsplit

import requests
import psutil

SOURCE = Path(__file__).resolve().parents[1]
RUNTIME = Path(__file__).resolve().parent / 'runtime' / 'licenciados'
RE_ID = re.compile(r'BF-[A-F0-9]{8}')


def salvar(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, path)


def validar_url(url):
    url = str(url or '').rstrip('/')
    p = urlsplit(url)
    if p.username or p.password or p.query or p.fragment:
        raise ValueError('Use a URL base da API, sem senha, query ou fragmento.')
    if p.scheme != 'https' and not (p.scheme == 'http' and p.hostname in ('127.0.0.1', 'localhost')):
        raise ValueError('A API exige HTTPS (HTTP apenas para teste local).')
    if not p.hostname:
        raise ValueError('URL da API invalida.')
    return url


def configuracao_local():
    if str(SOURCE) not in sys.path:
        sys.path.insert(0, str(SOURCE))
    import botpai_servidor
    with open(SOURCE/'settings/botpai.json', encoding='utf-8-sig') as f:
        opcoes = json.load(f)
    try:
        with open(SOURCE/'settings/webapp.json', encoding='utf-8-sig') as f:
            web = json.load(f)
    except (OSError, ValueError):
        web = {}
    host_file = SOURCE/'settings/botpai_host.json'
    if host_file.exists():
        host = json.loads(host_file.read_text(encoding='utf-8'))
    else:
        host = {'runner_id': 'local-' + secrets.token_urlsafe(24)}
        salvar(host_file, host)
    return {'api_url': 'http://127.0.0.1:' + str(int(os.environ.get('PORT') or web.get('porta') or 8080)),
            'runner_key': botpai_servidor.runner_key(), 'runner_id': host['runner_id'],
            'capacidade': max(1, min(50, int(opcoes.get('max_filhos', 1))))}


RL_URL = 'https://rlstoresite.rlstore.shop/reapi'   # só exibida no bot; quem chama é estoque_rl.py


def memoria_mb():
    """Memória do start.py e de tudo o que ele abriu (principal + filhos)."""
    try:
        raiz = psutil.Process(os.getppid())
        total = 0
        for proc in [raiz, *raiz.children(recursive=True)]:
            try:
                total += proc.memory_info().rss
            except psutil.Error:
                pass
        return total // 2**20
    except psutil.Error:
        return None


def caminho_bot(bot_id):
    if not RE_ID.fullmatch(str(bot_id)):
        raise ValueError('ID do bot invalido.')
    for parte in (RUNTIME, RUNTIME.parent):
        if parte.is_symlink() or getattr(parte, 'is_junction', lambda: False)():
            raise ValueError('Runtime nao pode ser um link ou junction.')
    raiz = RUNTIME.resolve()
    path = (raiz / bot_id).resolve()
    if path.parent != raiz:
        raise ValueError('Diretorio do bot fora do runtime.')
    return path


def _copiar_codigo(path, dono_id):
    # Copia apenas dependências Python locais, nunca a pasta do projeto inteira.
    pendentes, vistos = ['bot'], set()
    while pendentes:
        nome = pendentes.pop()
        if nome in vistos:
            continue
        vistos.add(nome)
        arquivo = SOURCE / (nome + '.py')
        if not arquivo.is_file() or arquivo.is_symlink():
            continue
        texto = arquivo.read_text(encoding='utf-8-sig')
        for n in ast.walk(ast.parse(texto)):
            if isinstance(n, ast.Import):
                pendentes.extend(a.name.split('.')[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.module:
                pendentes.append(n.module.split('.')[0])
        texto = texto.replace('RAMON STORE', 'MINHA LOJA').replace('Ramon Store', 'Minha loja')
        if nome == 'bot':
            # IDs antigos fixos de administração nunca seguem para uma instalação alugada.
            tree = ast.parse(texto)
            class LimparIDs(ast.NodeTransformer):
                def visit_Constant(self, n):
                    if isinstance(n.value, int) and n.value in (7240103075, 8079098401, -1002573223312):
                        novo = (ast.Constant(int(dono_id)) if dono_id is not None else
                                ast.parse('int(api.CredentialsChange.id_dono())', mode='eval').body)
                        return ast.copy_location(novo, n)
                    return n
            texto = ast.unparse(ast.fix_missing_locations(LimparIDs().visit(tree)))
        (path / arquivo.name).write_text(texto, encoding='utf-8')
    shutil.copyfile(SOURCE / 'bot_pai' / 'filho_bootstrap.py', path / 'filho_bootstrap.py')
    _copiar_loja_web(path)


# Só as páginas da loja: admin.html, botpai.html e revenda.html não são servidas no filho.
LOJA_WEB_ARQUIVOS = ('index.html', 'checkout.html')


def _copiar_loja_web(path):
    origem, destino = SOURCE / 'webapp_static', path / 'webapp_static'
    (destino / 'pwa').mkdir(parents=True, exist_ok=True)
    arquivos = [origem / n for n in LOJA_WEB_ARQUIVOS] + sorted((origem / 'pwa').iterdir())
    for arquivo in arquivos:
        if not arquivo.is_file() or arquivo.is_symlink():
            continue
        alvo = destino / arquivo.relative_to(origem)
        if arquivo.suffix in ('.html', '.webmanifest', '.js'):
            texto = arquivo.read_text(encoding='utf-8-sig')
            alvo.write_text(texto.replace('RAMON STORE', 'MINHA LOJA').replace('Ramon Store', 'Minha loja'), encoding='utf-8')
        else:
            shutil.copyfile(arquivo, alvo)


def exportar_pacote(destino):
    """Pacote distribuível com código e modelos; nenhum dado da instalação principal."""
    destino = Path(destino).resolve()
    if destino.exists():
        raise ValueError('O arquivo de destino ja existe. Escolha outro nome.')
    destino.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        pasta = Path(tmp)
        _copiar_codigo(pasta, None)
        _copiar_catalogo_emojis(pasta)
        (pasta / 'settings').mkdir()
        (pasta / 'botoes').mkdir()
        (pasta / 'bot_pai').mkdir()
        modelo = json.loads((SOURCE/'settings/credenciais.example.json').read_text(encoding='utf-8-sig'))
        modelo.update(_emojis_principais())  # pacote de emojis premium dos serviços
        salvar(pasta/'settings/credenciais.example.json', modelo)
        if (SOURCE/'settings/player_service_emojis.json').is_file():
            shutil.copyfile(SOURCE/'settings/player_service_emojis.json', pasta/'settings/player_service_emojis.json')
        shutil.copyfile(SOURCE/'requirements.txt', pasta/'requirements.txt')
        for nome in ('gerenciador.py', 'filho_bootstrap.py', 'cliente.example.json'):
            shutil.copyfile(SOURCE/'bot_pai'/nome, pasta/'bot_pai'/nome)
        for botao in (SOURCE/'botoes').glob('*.txt'):
            (pasta/'botoes'/botao.name).write_text(_rotulo_botao(botao), encoding='utf-8')
        (pasta/'INICIAR.txt').write_text(
            'Instale Python e execute: python -m pip install -r requirements.txt\n'
            'Baixe sua configuracao individual no painel do Bot Pai.\n'
            'Execute: python bot_pai/gerenciador.py --config SEU-ARQUIVO-cliente.json\n'
            'Mantenha esta maquina ligada. Nao rode duas copias do mesmo bot.\n', encoding='utf-8')
        with zipfile.ZipFile(destino, 'w', zipfile.ZIP_DEFLATED) as arquivo:
            for item in pasta.rglob('*'):
                if item.is_file():
                    arquivo.write(item, item.relative_to(pasta))
    return destino


# Emojis premium (custom emoji) já usados pelo bot principal. Se o dono do bot
# filho não tiver Telegram Premium, o Telegram mostra o emoji comum de fallback.
_OK = '<tg-emoji emoji-id="5350486389806868244">✅</tg-emoji>'
_GLOBO = '<tg-emoji emoji-id="5447410659077661506">🌐</tg-emoji>'

TEXTOS = {
    'start': ('👋 Olá, <b>{first_name}</b>! Bem-vindo à nossa loja.\n\n'
              '🍿 Compre streamings de forma automática\n'
              '💠 Adição de saldo rápida e segura\n\n'
              '🧾 <b>Seu perfil:</b>\n'
              '├👤 <b>Nome:</b> {first_name}\n'
              '├🆔 <b>ID:</b> <code>{id}</code>\n'
              '└💸 <b>Saldo:</b> R$ {saldo}\n\n'
              '👇 Escolha uma opção abaixo.'),
    'perfil': ('👤 <b>Seu perfil</b>\n\n'
               '├📛 <b>Nome:</b> {full_name}\n'
               '├🆔 <b>ID:</b> <code>{id}</code>\n'
               '└💸 <b>Saldo:</b> R$ {saldo}'),
    'menu_comprar': '🛒 <b>Catálogo</b>\n\n💸 <b>Saldo:</b> R$ {saldo}\n\n👇 Escolha um produto.',
    'adicionar_saldo': '💠 <b>Adicionar saldo</b>\n\n💸 <b>Saldo atual:</b> R$ {saldo}',
    'exibir_servico': ('📺 <b>{nome_servico}</b>\n\n📝 {descricao}\n\n'
                       '💰 <b>Valor:</b> R$ {valor}\n📦 <b>Estoque:</b> {estoque}\n'
                       '⏳ <b>Duração:</b> {duracao}'),
    'mensagem_comprou': (f'{_OK} <b>Compra aprovada!</b>\n\n'
                         '📺 <b>Serviço:</b> {nome}\n'
                         '💰 <b>Valor:</b> R$ {valor}\n'
                         '📧 <b>Login:</b> <code>{email}</code>\n'
                         '🔑 <b>Senha:</b> <code>{senha}</code>\n'
                         '⏳ <b>Validade:</b> {duracao} dia(s)\n\n'
                         '📝 {descricao}'),
    'pix_automatico': ('💠 <b>Pagamento PIX</b>\n\n💰 <b>Valor:</b> R$ {valor}\n'
                       '📋 <b>Código:</b> <code>{pix_copia_cola}</code>\n🆔 <b>ID:</b> {id_pagamento}'),
    'pix_manual': '💬 Fale com o suporte da loja para adicionar saldo.',
    'pagamento_expirado': '⏰ Pagamento {id_pagamento} expirado. Gere outro para continuar.',
    'pagamento_aprovado': f'{_OK} Pagamento {{id_pagamento}} aprovado: R$ {{valor}}.',
    'giftcard': '🎁 Gift card resgatado! 💸 Saldo: R$ {saldo}',
    'alugar_bot': f'{_GLOBO} Entre em contato com o administrador da sua loja.',
    'categoriasservicos': '📂 Escolha uma categoria.',
    'pix_gerado_inline': '💠 PIX: {pix_copia_cola}',
    'aprovado_inline': f'{_OK} Pagamento aprovado.',
}

# Textos que versões anteriores gravavam nos filhos (sem emoji). Se o arquivo do
# filho ainda estiver exatamente assim, o dono nunca personalizou: atualizamos.
TEXTOS_ANTIGOS = {
    'start': 'Olá, {first_name}! Bem-vindo à sua loja.\nEscolha uma opção abaixo.',
    'perfil': '<b>Seu perfil</b>\nNome: {full_name}\nID: {id}\nSaldo: R$ {saldo}',
    'menu_comprar': '<b>Catálogo</b>\nSaldo: R$ {saldo}\nEscolha um produto.',
    'adicionar_saldo': '<b>Adicionar saldo</b>\nSaldo: R$ {saldo}',
    'exibir_servico': '<b>{nome_servico}</b>\n{descricao}\nValor: R$ {valor}\nEstoque: {estoque}\nDuração: {duracao}',
    'mensagem_comprou': '<b>Compra aprovada</b>\n{servico}\nLogin: {email}\nSenha: {senha}\n{descricao}',
    'pix_automatico': '<b>Pagamento PIX</b>\nValor: R$ {valor}\nCódigo: <code>{pix_copia_cola}</code>\nID: {id_pagamento}',
    'pix_manual': 'Fale com o suporte da loja para adicionar saldo.',
    'pagamento_expirado': 'Pagamento {id_pagamento} expirado. Gere outro para continuar.',
    'pagamento_aprovado': 'Pagamento {id_pagamento} aprovado: R$ {valor}.',
    'giftcard': 'Gift card resgatado. Saldo: R$ {saldo}',
    'alugar_bot': 'Entre em contato com o administrador da sua loja.',
    'categoriasservicos': 'Escolha uma categoria.',
    'pix_gerado_inline': 'PIX: {pix_copia_cola}',
    'aprovado_inline': 'Pagamento aprovado.',
}

# Chaves de credenciais com os pacotes de emojis premium dos serviços (Netflix,
# HBO etc.). Não são dados particulares da loja principal.
CHAVES_EMOJI = ('service_emoji_pack_link', 'service_emoji_pack_name',
                'service_emoji_ids', 'service_emoji_map')


def _rotulo_botao(arq):
    """Rótulo do botão da loja principal, com emoji; sem a marca da loja principal."""
    try:
        texto = arq.read_text(encoding='utf-8-sig').strip()
    except Exception:
        texto = ''
    texto = texto.replace('RAMON STORE', 'MINHA LOJA').replace('Ramon Store', 'Minha loja')
    if not texto or re.search(r'ramon|https?://|t\.me/', texto, re.I):
        texto = arq.stem.replace('_', ' ').upper()
    return texto


def _aplicar_visual(path):
    """Emojis nos botões/textos e pacote de emojis premium, sem apagar personalizações."""
    for arq in (SOURCE / 'botoes').glob('*.txt'):
        destino = path / 'botoes' / arq.name
        antigo = arq.stem.replace('_', ' ').upper()
        atual = destino.read_text(encoding='utf-8-sig').strip() if destino.exists() else None
        if atual is None or atual == antigo:
            destino.write_text(_rotulo_botao(arq), encoding='utf-8')
    for nome, texto in TEXTOS.items():
        destino = path / 'textos' / (nome + '.txt')
        atual = destino.read_text(encoding='utf-8-sig') if destino.exists() else None
        if atual is None or atual.strip() == TEXTOS_ANTIGOS.get(nome, '').strip():
            destino.write_text(texto, encoding='utf-8')
    origem = SOURCE / 'settings' / 'player_service_emojis.json'
    destino = path / 'settings' / 'player_service_emojis.json'
    if origem.is_file() and not destino.exists():
        shutil.copyfile(origem, destino)
    _copiar_catalogo_emojis(path)


def _copiar_catalogo_emojis(path):
    """Distribui somente IDs visuais; preserva escolhas locais e não copia outros dados."""
    origem = SOURCE / 'database' / 'emojis_premium.json'
    destino = path / 'database' / 'emojis_premium.json'
    try:
        dados = json.loads(origem.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return
    try:
        local = json.loads(destino.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        local = {}
    if not isinstance(dados, dict) or not isinstance(local, dict):
        return
    import emojis_premium
    for chave in ('pacote', 'emojis'):
        local[chave] = {**emojis_premium._limpar(dados.get(chave)),
                        **emojis_premium._limpar(local.get(chave))}
    salvar(destino, local)


def _emojis_principais():
    try:
        principal = json.loads((SOURCE / 'settings' / 'credenciais.json').read_text(encoding='utf-8-sig'))
    except Exception:
        return {}
    return {k: principal[k] for k in CHAVES_EMOJI if principal.get(k)}


def _aplicar_pagamentos(cred, config):
    """Gateways, PIX automático/manual e limites configurados no painel do Bot Pai."""
    gw_cred = cred.setdefault('gateway_pagamento', {})
    gateways = dict(config.get('gateways') or {})
    if config.get('token_mp') and not gateways.get('mercado_pago'):
        gateways['mercado_pago'] = {'token': config['token_mp']}
    if config.get('pushinpay_token') and not gateways.get('pushinpay'):
        gateways['pushinpay'] = {'token': config['pushinpay_token']}
    for nome in ('mercado_pago', 'pushinpay', 'misticpay', 'virtualpay', 'nexget'):
        if gateways.get(nome):
            gw_cred[nome] = dict(gateways[nome])
        elif nome in cred.get('gateways_do_painel', []):
            gw_cred.pop(nome, None)  # removido no painel; o que foi salvo pelo /admin do filho fica
    cred['gateways_do_painel'] = [nome for nome in gateways if gateways[nome]]
    cred['token_mp'] = (gw_cred.get('mercado_pago') or {}).get('token', '')
    ativo = config.get('gateway_ativo')
    if 'gateway_ativo' not in config:
        # Painéis antigos não escolhiam gateway: usa o primeiro que tiver credencial.
        ativo = next((n for n in ('mercado_pago', 'pushinpay') if gateways.get(n)), 'mercado_pago')
    escolhida = gw_cred.get('selecionada')
    local = not gateways.get(ativo) and not gateways.get(escolhida) and bool(gw_cred.get(escolhida))
    if not local:
        # Sem gateway ativo o PIX automático fica desligado; o bot ainda espera um nome aqui.
        gw_cred['selecionada'] = ativo or 'mercado_pago'
    if local:
        pass  # gateway configurada pelo /admin do filho: mantém a escolha e o liga/desliga de lá
    elif 'pix_automatico' in config:
        cred['status_pix_auto'] = 'on' if config['pix_automatico'] else 'off'
    else:
        cred['status_pix_auto'] = 'on' if gateways.get(ativo) else 'off'
    cred['status_pix_manu'] = 'on' if config.get('pix_manual') else 'off'
    # Pagador fixo das cobranças, definido pelo dono no painel (sem ele, usa pessoas.json).
    if config.get('pagador'):
        cred['pagador_fixo'] = {'nome': config['pagador']['nome'], 'cpf': config['pagador']['cpf']}
    else:
        cred.pop('pagador_fixo', None)
    for chave in ('min_pix', 'max_pix', 'expiracao_pix', 'bonus_pix', 'bonus_pix_min'):
        if chave in config:
            valor = config[chave]
            cred[chave] = int(valor) if chave in ('expiracao_pix', 'bonus_pix') else valor


def _aplicar_entrada(cred, config):
    """Entrada obrigatória do painel -> chaves que o bot.py já usa (grupo/bot reserva)."""
    if 'entrada_obrigatoria' not in config:
        return  # painel nunca mexeu: mantém o que o bot tiver
    destino = config.get('entrada_destino') or 'outro'
    grupo_link = '' if destino == 'nenhum' else str(config.get('entrada_link') or '')
    grupo_id = config.get('canal_vendas') if destino == 'referencia' else config.get('entrada_id')
    try:
        grupo_id = int(grupo_id or 0) if grupo_link else 0
    except (TypeError, ValueError):
        grupo_id = 0
    cred.update(bot_reserva_verificacao='on' if config.get('entrada_obrigatoria') else 'off',
                grupo_reserva_url=grupo_link, grupo_reserva_id=grupo_id,
                bot_reserva_url=str(config.get('entrada_bot') or ''))


def preparar(bot, api_url, runner_id):
    path = caminho_bot(bot['id'])
    novo = not path.exists()
    path.mkdir(parents=True, exist_ok=True)
    _copiar_codigo(path, bot['dono_id'])
    for pasta in ('settings', 'textos', 'botoes', 'database/users', 'historicos', 'log'):
        (path / pasta).mkdir(parents=True, exist_ok=True)
    arquivo = path / 'settings' / 'credenciais.json'
    if arquivo.exists():
        cred = json.loads(arquivo.read_text(encoding='utf-8-sig'))
    else:
        cred = json.loads((SOURCE / 'settings' / 'credenciais.example.json').read_text(encoding='utf-8-sig'))
        # Não propaga valores particulares, nem mesmo os presentes no modelo.
        cred.update(stock_api_key=secrets.token_urlsafe(32), token_mp='', user_bot='',
                    bot_reserva_url='', grupo_reserva_url='', grupo_reserva_id=0,
                    bot_reserva_verificacao='off', link_suporte='', gateway_pagamento={})
    # Pacote de emojis premium dos serviços: só preenche se o filho ainda não tiver.
    for chave, valor in _emojis_principais().items():
        if not cred.get(chave):
            cred[chave] = valor
    config = bot.get('config') or {}
    cred.update({'api-bot': bot['token'], 'id_dono': int(bot['dono_id']),
                 'user_bot': bot['username'], 'botpai_nome_loja': bot['nome_loja'],
                 'botpai_imagem_url': config.get('imagem_url', ''),
                 'link_suporte': config.get('suporte') or 'https://t.me/' + bot['username'],
                 'token_mp': config.get('token_mp', ''), 'child_bot_id': bot['id'],
                 'child_api_only': bot['estoque_modo'] != 'proprio',
                 'stock_api_provider': bot['estoque_modo'] if bot['estoque_modo'] in ('rl', 'central_rl') else '',
                 'stock_rl_key': config.get('rl_chave', '') if bot['estoque_modo'] == 'central_rl' else '',
                 'reseller_admin_id': str(bot['dono_id']), 'vencimento_bot': '01/01/2099',
                 'central_stock_api_url': {'central': api_url, 'central_rl': api_url, 'rl': RL_URL}.get(bot['estoque_modo'], ''),
                 'central_stock_api_key': {'central': bot['segredo'], 'central_rl': bot['segredo'],
                                           'rl': config.get('rl_chave', '')}.get(
                     bot['estoque_modo'], ''),
                 'sale_price_markup_percent': config.get('markup_percentual', 0)})
    _aplicar_pagamentos(cred, config)
    # Canais definidos no painel (vazio = mensagens vão para o dono no privado).
    cred['botpai_canal_vendas'] = str(config.get('canal_vendas') or '')
    cred['destino_log'] = str(config.get('canal_log') or bot['dono_id'])
    _aplicar_entrada(cred, config)
    if 'boas_vindas_ativo' in config:
        # Aviso de novo cliente no canal de referências (lido por boas_vindas.py no filho).
        cred['boas_vindas'] = {'ativo': bool(config.get('boas_vindas_ativo') and config.get('canal_vendas')),
                               'canal': str(config.get('canal_vendas') or ''),
                               'texto': config.get('boas_vindas_texto') or '',
                               'foto': config.get('boas_vindas_foto', True),
                               'emojis': config.get('boas_vindas_emojis') or {}}
    salvar(arquivo, cred)
    salvar(path / 'licenca.json', {'api_url': api_url, 'bot_id': bot['id'],
                                  'segredo': bot['segredo'], 'runner_id': runner_id})
    if novo:
        salvar(path / 'database' / 'acessos.json', {'acessos': []})
        salvar(path / 'database' / 'admins.json', {'admins': []})
        salvar(path / 'settings' / 'notify.json', {'tipo_texto': 0, 'status_notify': 'off', 'id_grupo': int(bot['dono_id'])})
        salvar(path / 'backup_config.json', {'auto_backup_enabled': False})
    # Mesmos pagadores do Bot Pai, atualizados a cada início. O pacote externo não traz esse arquivo.
    pessoas = SOURCE / 'pessoas.json'
    if pessoas.is_file():
        shutil.copyfile(pessoas, path / 'pessoas.json')
    elif not (path / 'pessoas.json').exists():
        salvar(path / 'pessoas.json', {'pessoa': []})
    if 'admins' in config:
        # A lista do painel é a oficial (o dono é admin sempre, mesmo fora da lista).
        salvar(path / 'database' / 'admins.json',
               {'admins': [{'id': int(i)} for i in config['admins'] if str(i).isdigit()]})
    # Novos e antigos: coloca emojis em botões/textos que o dono não personalizou.
    _aplicar_visual(path)
    salvar(path / '.instancia.json', {'versao': bot['versao'], 'reiniciar_em': bot.get('reiniciar_em', 0)})
    return path


# Menor que a concessão de 90 s do servidor: outro gerenciador nunca roda o mesmo bot junto.
TOLERANCIA_FALHA_SEG = 60


def falha_temporaria(erro):
    """Rede, servidor lento ou reiniciando. Recusa do servidor (4xx) não é temporária."""
    if isinstance(erro, requests.HTTPError):
        status = getattr(erro.response, 'status_code', 0)
        return status == 429 or status >= 500
    return isinstance(erro, requests.RequestException)


class Gerenciador:
    def __init__(self, config):
        self.cfg = config
        self.url = validar_url(config.get('api_url'))
        self.runner_id = config['runner_id']
        self.processos, self.versoes, self.logs = {}, {}, {}
        self.apagados = []
        self.parados = set()
        self.confirmado_em = time.monotonic()

    def parar(self, bot_id):
        proc = self.processos.pop(bot_id, None)
        if proc:
            self.parados.add(bot_id)
        if proc and proc.poll() is None:
            filhos = []
            if os.name == 'nt':
                try:
                    filhos = psutil.Process(proc.pid).children(recursive=True)
                    for filho in reversed(filhos):
                        try:
                            filho.terminate()
                        except psutil.NoSuchProcess:
                            pass
                except (psutil.Error, TypeError):
                    pass
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            if filhos:
                _, vivos = psutil.wait_procs(filhos, timeout=3)
                for filho in vivos:
                    try:
                        filho.kill()
                    except psutil.NoSuchProcess:
                        pass
        arquivo = self.logs.pop(bot_id, None)
        if arquivo:
            arquivo.close()

    def ciclo(self):
        estados = {id: {'rodando': False, 'erro': ''} for id in self.parados}
        for bot_id, proc in self.processos.items():
            rodando = proc.poll() is None
            estado = {'fase': 'iniciando', 'pronto': False, 'codigo': ''}
            try:
                lido = json.loads((caminho_bot(bot_id)/'.estado.json').read_text(encoding='utf-8'))
                if 0 <= time.time() - float(lido.get('atualizado_em', 0)) < 90:
                    estado.update({k: lido.get(k) for k in ('fase', 'pronto', 'codigo')})
            except (OSError, ValueError, TypeError):
                pass
            if not rodando:
                estado.update(fase='falha_inicializacao', pronto=False)
            estados[bot_id] = {**estado, 'rodando': rodando,
                              'erro': estado['fase'] in ('falha_inicializacao', 'falha_telegram')}
        individual = bool(self.cfg.get('bot_id'))
        payload = {'runner_id': self.runner_id, 'estados': estados, 'apagados': self.apagados,
                   'capacidade': self.cfg.get('capacidade', 50)}
        if individual:
            payload.update(bot_id=self.cfg['bot_id'], chave=self.cfg['chave'])
        else:
            payload.update(runner_key=self.cfg['runner_key'], memoria_mb=memoria_mb())
        resposta = requests.post(self.url + '/api/botpai/' + ('instancia' if individual else 'runner'),
                                 json=payload, timeout=(8, 20))
        resposta.raise_for_status()
        dados = resposta.json()
        self.confirmado_em = time.monotonic()
        bots = {b['id']: b for b in dados['bots']}
        # Chamada sem erro confirma que os recibos anteriores chegaram ao servidor.
        self.apagados.clear()
        self.parados.clear()
        for bot_id in list(self.processos):
            if bot_id not in bots:
                self.parar(bot_id)
        for bot_id in dados.get('apagar', []):
            self.parar(bot_id)
            path = caminho_bot(bot_id)
            if path.exists():
                shutil.rmtree(path)
            self.apagados.append(bot_id)
        for bot_id, bot in bots.items():
            versao = (bot['versao'], bot.get('reiniciar_em', 0))
            proc = self.processos.get(bot_id)
            if proc and proc.poll() is None and self.versoes.get(bot_id) == versao:
                continue
            if proc and proc.poll() is not None:
                print(f'[{bot_id}] Processo parou sozinho (codigo {proc.returncode}). Reiniciando.', flush=True)
            self.parar(bot_id)
            path = preparar(bot, self.url, self.runner_id)
            salvar(path/'.estado.json', {'fase': 'iniciando', 'pronto': False, 'atualizado_em': time.time()})
            env = dict(os.environ, PYTHONIOENCODING='utf-8', BOTPAI_FILHO='1',
                       BOTPAI_PAINEL_URL=(dados.get('api_url') or self.url) + '/botpai')
            log = open(path / 'execucao.log', 'ab')
            self.logs[bot_id] = log
            try:
                self.processos[bot_id] = subprocess.Popen([sys.executable, '-u', 'filho_bootstrap.py'],
                    cwd=path, env=env, stdout=log, stderr=log,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            except Exception:
                self.logs.pop(bot_id).close()
                raise
            self.versoes[bot_id] = versao
            print(f'[{bot_id}] Processo iniciado.', flush=True)

    def tratar_falha(self, erro):
        """Falha curta mantém os bots no ar; sem confirmação dentro da tolerância, para todos."""
        if falha_temporaria(erro) and time.monotonic() - self.confirmado_em < TOLERANCIA_FALHA_SEG:
            return False
        self.encerrar()
        return True

    def encerrar(self):
        for bot_id in list(self.processos):
            self.parar(bot_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default=str(Path(__file__).with_name('gerenciador.json')))
    parser.add_argument('--exportar', help='Gera um ZIP limpo para um cliente hospedar seu proprio bot.')
    parser.add_argument('--local', action='store_true', help='Hospeda os filhos no mesmo servidor do site principal.')
    args = parser.parse_args()
    if args.exportar:
        print('Pacote criado:', exportar_pacote(args.exportar))
        return
    config_path = Path(args.config)
    if args.local:
        config = configuracao_local()
    else:
        if not config_path.exists():
            raise SystemExit('Crie gerenciador.json usando gerenciador.example.json (ou cliente.example.json).')
        config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    if not config.get('runner_id'):
        config['runner_id'] = secrets.token_urlsafe(24)
        salvar(config_path, config)
    manager = Gerenciador(config)
    def parar_por_sinal(signum, frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, parar_por_sinal)
    try:
        while True:
            try:
                manager.ciclo()
            except Exception as erro:
                parou = manager.tratar_falha(erro)
                print(f'[BOTPAI] Falha na sincronizacao ({type(erro).__name__}). '
                      f'{"Bots parados" if parou else "Bots mantidos no ar"}. Nova tentativa em 15s.', flush=True)
            time.sleep(15)
    except KeyboardInterrupt:
        print('[BOTPAI] Encerrando os bots desta maquina.', flush=True)
    finally:
        manager.encerrar()


if __name__ == '__main__':
    main()
