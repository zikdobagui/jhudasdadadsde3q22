# -*- coding: utf-8 -*-
"""
Equipe com permissões do painel web.

O ADM (dono ou admin do bot) cadastra pessoas da equipe (ex.: suporte) pelo ID do Telegram e escolhe
quais áreas do painel web cada uma pode abrir. Quem é da equipe NÃO vira admin do bot: no Telegram
continua um usuário comum; só entra no painel web (pelo /painel ou pelo código do Telegram) e só vê
as abas liberadas.

Os dados ficam em database/equipe.json (a pasta database/ é preservada nas atualizações).
"""
import json
import os
import threading
import time

ARQ = os.path.join('database', 'equipe.json')
_lock = threading.RLock()

# (chave, rótulo, descrição curta) — as chaves são as abas do painel web que podem ser delegadas.
PERMISSOES = [
    ('dash', '📊 Resumo', 'Números de vendas e depósitos e o sininho de avisos.'),
    ('tickets', '💬 Atendimentos', 'Ver e responder os tickets dos clientes.'),
    ('sac', '💬 SAC', 'Ler e responder tickets, sugestões e reclamações do SAC.'),
    ('revenda', '🤝 Revenda', 'Ver e atualizar os pedidos de aluguel de bot (revenda).'),
    ('estoque', '📦 Estoque', '⚠️ Sensível: Adicionar, editar e remover serviços e logins.'),
    ('imagens', '🖼️ Imagens', 'Trocar as imagens dos aplicativos no site.'),
    ('clientes', '👥 Clientes', '⚠️ Sensível: Ver clientes, mexer no saldo e banir/desbanir.'),
    ('vendas', '🧾 Vendas', 'Ver o histórico de vendas e depósitos.'),
    ('pagamentos', '💳 Pagamentos', '⚠️ Sensível: Ver PIX e ajustar limites/bônus (as chaves dos gateways continuam só com o ADM).'),
    ('ofertas', '⚡ Ofertas', 'Criar e encerrar ofertas relâmpago.'),
    ('gifts', '🎁 Gift cards', '⚠️ Sensível: Criar e apagar gift cards.'),
    ('cupons', '🏷️ Cupons', '⚠️ Sensível: Criar e desativar cupons de desconto.'),
    ('promocoes', '📣 Promoções', 'Configurar as promoções automáticas.'),
    ('natal', '🎆 Ano-Novo', 'Evento de Ano-Novo e caixa surpresa.'),
    ('config', '⚙️ Ajustes', '⚠️ Sensível: Manutenção, transmissão para todos, API de estoque e grupo obrigatório.'),
]
CHAVES = tuple(p[0] for p in PERMISSOES)
# Nunca delegáveis (só admin completo): admins, equipe, botpai.
NUNCA = ('admins', 'equipe', 'botpai')


class ErroEquipe(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


def rotulo(chave):
    for k, r, _ in PERMISSOES:
        if k == chave:
            return r
    return chave


# ------------------------------------------------------------------ arquivo
def _ler(para_gravar=False):
    try:
        with open(ARQ, 'r', encoding='utf-8-sig') as f:
            d = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f'[EQUIPE] nao consegui ler {ARQ}: {e}')
        if para_gravar:      # nunca sobrescreve um arquivo estragado (perderia a equipe inteira)
            raise ErroEquipe('Não consegui ler o cadastro da equipe (database/equipe.json). Confira o arquivo.', 500)
        return {}
    membros = d.get('membros') if isinstance(d, dict) else None
    return membros if isinstance(membros, dict) else {}


def _gravar(membros):
    pasta = os.path.dirname(ARQ)
    if pasta:
        os.makedirs(pasta, exist_ok=True)
    tmp = f'{ARQ}.{os.getpid()}.{threading.get_ident()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'membros': membros}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ARQ)


def _uid(v):
    try:
        s = str(v).strip()
        if not s.isdigit():
            raise ValueError
        uid = int(s)
    except Exception:
        raise ErroEquipe('Informe o ID numérico do Telegram.')
    if uid <= 0 or uid >= 10 ** 13:      # 10**13 em diante são contas do site, não do Telegram
        raise ErroEquipe('Informe o ID numérico do Telegram.')
    return uid


def _eh_admin_bot(uid):
    """Dono ou admin do bot (esses já têm acesso completo e não entram na equipe)."""
    try:
        import central as api
        return int(uid) == int(api.CredentialsChange.id_dono()) or bool(api.Admin.verificar_admin(int(uid)))
    except Exception:
        return False


def _limpar_perms(permissoes):
    if not isinstance(permissoes, (list, tuple, set)):
        raise ErroEquipe('Permissões inválidas.')
    out = []
    for p in permissoes:
        p = str(p)
        if p not in CHAVES:
            raise ErroEquipe(f'Permissão inválida: {p[:30]}')
        if p not in out:
            out.append(p)
    return [k for k in CHAVES if k in out]      # sempre na ordem da lista


def _item(uid, m):
    return {'id': int(uid), 'nome': m.get('nome') or '', 'permissoes': list(m.get('permissoes') or []),
            'criado_em': m.get('criado_em') or '', 'atualizado_em': m.get('atualizado_em') or ''}


# ------------------------------------------------------------------ API
def listar():
    with _lock:
        membros = _ler()
    return sorted((_item(k, v) for k, v in membros.items() if str(k).isdigit()), key=lambda x: (x['nome'].lower(), x['id']))


def obter(uid):
    try:
        uid = int(uid)
    except Exception:
        return None
    with _lock:
        m = _ler().get(str(uid))
    return _item(uid, m) if isinstance(m, dict) else None


def eh_membro(uid):
    return obter(uid) is not None


def permissoes(uid):
    """Conjunto de permissões do membro, ou None se não for da equipe."""
    m = obter(uid)
    if m is None:
        return None
    return {p for p in m['permissoes'] if p in CHAVES}


def salvar(uid, nome=None, permissoes=None):
    """Cadastra ou atualiza um membro. nome=None mantém o atual; permissoes=None mantém as atuais."""
    uid = _uid(uid)
    if _eh_admin_bot(uid):
        raise ErroEquipe('Esse ID já é dono/admin do bot (já tem acesso completo).')
    with _lock:
        membros = _ler(para_gravar=True)
        atual = membros.get(str(uid)) if isinstance(membros.get(str(uid)), dict) else {}
        agora = time.strftime('%Y-%m-%d %H:%M:%S')
        novo = {
            'nome': (str(nome).strip()[:60] if nome is not None else atual.get('nome', '')) or '',
            'permissoes': _limpar_perms(permissoes) if permissoes is not None else _limpar_perms(atual.get('permissoes') or []),
            'criado_em': atual.get('criado_em') or agora,
            'atualizado_em': agora,
        }
        membros[str(uid)] = novo
        _gravar(membros)
    return _item(uid, novo)


def alternar(uid, chave):
    """Liga/desliga uma permissão (usado pelos botões ✅/⬜ do bot)."""
    m = obter(uid)
    if m is None:
        raise ErroEquipe('Essa pessoa não está na equipe.', 404)
    if chave not in CHAVES:
        raise ErroEquipe('Permissão inválida.')
    perms = set(m['permissoes'])
    perms.symmetric_difference_update({chave})
    return salvar(uid, None, list(perms))


def remover(uid):
    try:
        uid = int(uid)
    except Exception:
        raise ErroEquipe('Informe o ID numérico do Telegram.')
    with _lock:
        membros = _ler(para_gravar=True)
        if membros.pop(str(uid), None) is None:
            return False
        _gravar(membros)
    return True
