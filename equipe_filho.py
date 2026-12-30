# -*- coding: utf-8 -*-
"""
Equipe com permissões nos bots filhos.

A fonte única fica no Bot Pai (tabela filho_equipe do database/botpai.db, ver botpai_servidor).
Este módulo tem:
  * a lista de permissões que o dono do filho pode delegar (abas do painel /botpai);
  * o cliente usado pelo bot filho (BOTPAI_FILHO=1) no menu "Equipe do Painel Web" do /admin:
    ele lê/grava a equipe no Pai pela rota /api/botpai/equipe-filho, autenticada pela licença
    (bot_id + segredo + runner_id do licenca.json), do mesmo jeito do /pagador e dos emojis.

A interface do Cliente imita o módulo equipe.py do Pai (listar/obter/salvar/alternar/remover/
rotulo/CHAVES/PERMISSOES/ErroEquipe), para o bot.py usar os mesmos menus nos dois casos.
"""
import json

from equipe import ErroEquipe


def _base_publica(lic):
    """Endereço público do site do Pai. A api_url do filho hospedado no mesmo servidor é 127.0.0.1
    (só funciona por dentro); o endereço que o cliente abre vem de BOTPAI_PAINEL_URL."""
    import os
    from urllib.parse import urlsplit
    painel = os.environ.get('BOTPAI_PAINEL_URL', '').strip().rstrip('/')
    if painel.endswith('/botpai'):
        painel = painel[:-len('/botpai')]
    if painel.startswith('https://'):
        return painel
    api = str((lic or {}).get('api_url') or '').rstrip('/')
    if (urlsplit(api).hostname or '') in ('127.0.0.1', 'localhost', '::1'):
        return ''
    return api


def link_painel_publico():
    """Link do painel do bot filho no site do Pai (sem chave: o dono entra com o link que recebeu)."""
    try:
        lic = _licenca('licenca.json')
    except Exception:
        lic = None
    base = _base_publica(lic) if lic else ''
    return f"{base}/botpai#id={lic['bot_id']}" if base and lic and lic.get('bot_id') else ''

ROTA = '/api/botpai/equipe-filho'
LIMITE_MEMBROS = 20

# (chave, rótulo, descrição) — as chaves são as abas do painel do bot filho (webapp_static/botpai.html).
PERMISSOES = [
    ('overview', '📊 Visão geral', 'Estado do bot e números da loja (sem ligar/desligar nem licença).'),
    ('clients', '👥 Clientes', '⚠️ Sensível: Ver clientes, mexer no saldo e banir/desbanir.'),
    ('messages', '✉️ Mensagens', '⚠️ Sensível: Mandar mensagem para um cliente ou para todos.'),
    ('natal', '🎆 Ano-Novo', '⚠️ Sensível: Evento de Ano-Novo, caixa surpresa, prêmios e cupons de desconto.'),
    ('sac', '💬 SAC', 'Ler e responder tickets, sugestões e reclamações do SAC.'),
    ('promo', '📣 Promoções', 'Configurar as promoções automáticas.'),
    ('store', '🏪 Loja', '⚠️ Sensível: Nome da loja, link de suporte, imagem e margem de preço (token e dono continuam só com o dono).'),
    ('welcome', '✨ Boas-vindas', 'Mensagem de boas-vindas no canal de vendas.'),
    ('accesstab', '🛡️ Acesso obrigatório', '⚠️ Sensível: Regra de entrada no canal/grupo antes de usar a loja.'),
]
CHAVES = tuple(p[0] for p in PERMISSOES)
# Nunca delegáveis: Licença, Equipe e canais (admins), Pagamentos, ligar/desligar/reiniciar,
# token/dono/hospedagem e a própria equipe.
NUNCA_TEXTO = 'Licença, Equipe e canais, Pagamentos, ligar/desligar o bot e a própria equipe ficam sempre só com o dono.'


def rotulo(chave):
    for k, r, _ in PERMISSOES:
        if k == chave:
            return r
    return chave


def limpar_perms(permissoes):
    if not isinstance(permissoes, (list, tuple, set)):
        raise ErroEquipe('Permissões inválidas.')
    out = set()
    for p in permissoes:
        p = str(p)
        if p not in CHAVES:
            raise ErroEquipe(f'Permissão inválida: {p[:30]}')
        out.add(p)
    return [k for k in CHAVES if k in out]


# ------------------------------------------------------------------ cliente (roda no bot filho)
SEM_CONEXAO = 'Sem conexão com o Bot Pai agora. Tente de novo em alguns minutos.'


def _licenca(caminho='licenca.json'):
    try:
        with open(caminho, encoding='utf-8-sig') as f:
            lic = json.load(f)
    except Exception:
        return None
    return lic if isinstance(lic, dict) and all(lic.get(k) for k in ('api_url', 'bot_id', 'segredo', 'runner_id')) else None


def _post(url, dados):
    import requests
    return requests.post(url, json=dados, timeout=(5, 15))


class Cliente:
    """Equipe do bot filho guardada no Pai. ator = ID de quem está mexendo (o Pai confere se é dono/admin)."""
    ErroEquipe = ErroEquipe
    PERMISSOES = PERMISSOES
    CHAVES = CHAVES
    rotulo = staticmethod(rotulo)

    def __init__(self, ator, caminho_licenca='licenca.json'):
        self.ator = ator
        self.caminho = caminho_licenca

    def _chamar(self, op, **dados):
        lic = _licenca(self.caminho)
        if not lic:
            raise ErroEquipe(SEM_CONEXAO, 503)
        corpo = {'bot_id': lic['bot_id'], 'segredo': lic['segredo'], 'runner_id': lic['runner_id'],
                 'usuario_id': self.ator, 'op': op, **dados}
        try:
            r = _post(str(lic['api_url']).rstrip('/') + ROTA, corpo)
            resposta = r.json() if r.content else {}
        except Exception as erro:
            print(f'[EQUIPE FILHO] sem conexão com o Bot Pai ({type(erro).__name__}).')
            raise ErroEquipe(SEM_CONEXAO, 503)
        if not isinstance(resposta, dict):
            raise ErroEquipe(SEM_CONEXAO, 503)
        if r.status_code != 200:
            if r.status_code >= 500 or not resposta.get('erro'):
                raise ErroEquipe(SEM_CONEXAO, 503)
            raise ErroEquipe(str(resposta['erro'])[:300], r.status_code)
        return resposta

    def listar(self):
        return list(self._chamar('listar').get('membros') or [])

    def obter(self, uid):
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            return None
        return next((m for m in self.listar() if int(m['id']) == uid), None)

    def salvar(self, uid, nome=None, permissoes=None):
        dados = {'user_id': str(uid)}
        if nome is not None:
            dados['nome'] = nome
        if permissoes is not None:
            dados['permissoes'] = list(permissoes)
        return self._chamar('salvar', **dados)['membro']

    def alternar(self, uid, chave):
        if chave not in CHAVES:
            raise ErroEquipe('Permissão inválida.')
        m = self.obter(uid)
        if m is None:
            raise ErroEquipe('Essa pessoa não está na equipe.', 404)
        perms = set(m['permissoes'])
        perms.symmetric_difference_update({chave})
        return self.salvar(uid, None, [k for k in CHAVES if k in perms])

    def remover(self, uid):
        return bool(self._chamar('remover', user_id=str(uid)).get('removido'))

    def link_painel(self):
        lic = _licenca(self.caminho)
        if not lic or not _base_publica(lic):
            return ''
        return f"{_base_publica(lic)}/botpai#id={lic['bot_id']}&equipe=1"

    def bot_id(self):
        lic = _licenca(self.caminho)
        return lic['bot_id'] if lic else ''
