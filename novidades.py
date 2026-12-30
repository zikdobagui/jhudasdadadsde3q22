# -*- coding: utf-8 -*-
"""Novidades do bot, escritas para o ADM. Ao reiniciar, o bot avisa os admins só do que ainda não avisou.

Para cada função nova, melhoria ou correção, acrescente um item NO FIM da lista, com um id novo e único.
tipo: 'novo', 'melhoria' ou 'correcao'. O texto aceita <b> e <i>.
"""
import html
import json
import os

NOVIDADES = [
    {'id': '2026-12-17-cupons', 'tipo': 'novo',
     'texto': '<b>Cupons de desconto.</b> Crie na aba 🏷️ Cupons do painel web (valor fixo ou %, limite de usos e validade). '
              'O cliente usa no carrinho, na tela do produto (botão 🏷️ Usar Cupom) e no site.'},
    {'id': '2026-12-17-promocoes', 'tipo': 'novo',
     'texto': '<b>Promoções automáticas.</b> Na aba 📣 Promoções automáticas do painel web: o bot manda, de tempos em tempos, '
              'uma mensagem de promoção para um cliente por vez, sem spam. Escreva várias mensagens (uma por linha) e ligue a chave. Começa desligado.'},
    {'id': '2026-12-17-promocoes-botoes', 'tipo': 'melhoria',
     'texto': 'As promoções automáticas agora saem com os botões <b>🛒 Abrir loja</b> e <b>🛍️ Ver catálogo</b>, para o cliente comprar na hora.'},
    {'id': '2026-12-17-painel-filhos', 'tipo': 'novo',
     'texto': 'Os donos dos bots filhos também gerenciam <b>cupons</b> e <b>promoções automáticas</b> pelo próprio painel.'},
    {'id': '2026-12-17-loja-web-filhos', 'tipo': 'novo',
     'texto': '<b>Loja web nos bots filhos.</b> Cada bot filho tem a própria loja no site, aberta pelo botão 🛍️ ABRIR LOJA no /start.'},
    {'id': '2026-12-17-carrinho-botoes', 'tipo': 'correcao',
     'texto': 'Os botões do carrinho (como <b>Finalizar compra</b>) voltaram a responder normalmente.'},
    {'id': '2026-12-17-loja-filho-ajustes', 'tipo': 'correcao',
     'texto': 'Na loja web do bot filho, o link de revenda (que não abria) foi escondido, e o /admin do filho não mostra mais um link de painel que não funcionava.'},
    {'id': '2026-12-17-loja-filho-paginas', 'tipo': 'correcao',
     'texto': 'A loja web dos bots filhos agora abre normalmente (antes aparecia o erro "index.html não encontrado").'},
    {'id': '2026-12-17-loja-cards', 'tipo': 'melhoria',
     'texto': 'A loja web (do bot principal e dos bots filhos) ganhou um visual mais caprichado nos cards dos produtos: preço em destaque, selo de estoque e botões novos.'},
    {'id': '2026-12-17-equipe-permissoes', 'tipo': 'novo',
     'texto': '<b>Equipe com permissões</b> (no bot principal). Cadastre quem ajuda na loja (ex.: suporte) pelo ID do Telegram e escolha o que cada um abre no '
              'painel web (ex.: só Atendimentos e SAC). A pessoa não vira admin do bot. Cadastre na aba 🧑‍💼 Equipe do painel web ou no bot: '
              '/admin → Painel no Telegram → Equipe do Painel Web. Ela entra enviando /painel ao bot ou com o código do Telegram na tela de login do painel.'},
    {'id': '2026-12-18-equipe-filhos', 'tipo': 'novo',
     'texto': '<b>Equipe com permissões também nos bots filhos.</b> O dono de cada bot filho cadastra quem ajuda (ex.: suporte) pelo ID do Telegram '
              'e escolhe o que cada pessoa abre no painel do bot (ex.: só SAC). Cadastra no painel do Bot Pai, na aba <b>Equipe e canais</b> → '
              '🧑‍💼 Equipe do painel, ou no /admin (ou /adm) do próprio bot → <b>👥 Cadastrar Suporte / Equipe</b>. A pessoa entra em '
              '/botpai → <b>Entrar como equipe</b>, com o ID do bot (BF-...) e o ID do Telegram dela, e recebe o código pelo próprio bot filho. '
              'Licença, pagamentos, admins e ligar/desligar continuam só com o dono. O botão da equipe agora aparece logo na primeira tela do /admin.'},
    {'id': '2026-12-27-ofertas-produtos', 'tipo': 'novo',
     'texto': '<b>Ofertas automáticas de produtos.</b> Na aba 📣 Promoções automáticas do painel, em <b>O que enviar</b>, escolha '
              '<b>Ofertas de produtos</b>: cada envio leva um produto com preço e botão de compra. Só entram produtos que dá para vender na hora.'},
    {'id': '2026-12-28-ofertas-para-todos', 'tipo': 'melhoria',
     'texto': '<b>Ofertas de produtos para todos os clientes.</b> Nas promoções automáticas, a opção Ofertas de produtos agora manda o produto '
              'para todos os clientes na mesma rodada, em vez de um cliente por vez. A pausa por cliente e o botão Parar promoções continuam valendo.'},
    {'id': '2026-12-30-ano-novo', 'tipo': 'novo',
     'texto': '<b>Tema de Ano-Novo.</b> O QR Code do Pix, a tela de pagamento e a loja trocaram o Natal pelo Ano-Novo. '
              'O evento de Natal deu lugar ao de Ano-Novo; os pedidos de Natal continuam na lista para responder.'},
]

TITULOS = {'novo': '🆕 <b>Novo</b>', 'melhoria': '✨ <b>Melhorado</b>', 'correcao': '🔧 <b>Corrigido</b>'}
ARQ_ESTADO = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'database', 'novidades_avisadas.json')


def _avisadas():
    try:
        with open(ARQ_ESTADO, 'r', encoding='utf-8') as f:
            return set(json.load(f))
    except Exception:
        return set()


def _salvar(ids):
    os.makedirs(os.path.dirname(ARQ_ESTADO), exist_ok=True)
    tmp = ARQ_ESTADO + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(sorted(ids), f)
    os.replace(tmp, ARQ_ESTADO)


def pendentes():
    ja = _avisadas()
    return [n for n in NOVIDADES if n['id'] not in ja]


def montar_texto(itens, nome_loja=''):
    partes = ['🚀 <b>Bot atualizado!</b>' + (f' · {html.escape(nome_loja)}' if nome_loja else ''),
              'Veja o que mudou:']
    for tipo in ('novo', 'melhoria', 'correcao'):
        do_tipo = [n for n in itens if n.get('tipo') == tipo]
        if do_tipo:
            partes.append('\n' + TITULOS[tipo])
            partes.extend('• ' + n['texto'] for n in do_tipo)
    return '\n'.join(partes)


def avisar_admins(enviar, admin_ids, nome_loja=''):
    """Manda as novidades ainda não avisadas. enviar(chat_id, texto) deve lançar exceção se falhar.
    Só marca como avisado se pelo menos um admin recebeu."""
    itens = pendentes()
    if not itens or not admin_ids:
        return 0
    texto = montar_texto(itens, nome_loja)
    recebidos = 0
    for aid in admin_ids:
        try:
            enviar(aid, texto)
            recebidos += 1
        except Exception as erro:
            print(f'[NOVIDADES] Falha ao avisar o admin {aid}: {erro}', flush=True)
    if recebidos:
        _salvar(_avisadas() | {n['id'] for n in itens})
    return recebidos
