# -*- coding: utf-8 -*-
"""Estoque da RL STORE nos bots filhos (https://rlstoresite.rlstore.shop/revenda/docs).

Cada compra gasta o saldo do dono do bot na RL. Por isso toda compra leva um pedido_id salvo em
disco ANTES da chamada: se a resposta se perder, a próxima venda do mesmo produto repete o mesmo
número e recebe o login já pago, sem pagar de novo.
"""
import json
import os
import threading
import time
import uuid

import requests

URL = 'https://rlstoresite.rlstore.shop/reapi'
PENDENTES = 'database/rl_pendentes.json'
CACHE_SEG, CACHE_FALHA_SEG = 60, 300
VALIDADE_PEDIDO = 80 * 86400   # a RL guarda o número por 90 dias
RECUSAS = (400, 402, 404, 409, 413)   # respostas definitivas: nada foi comprado

_lock = threading.RLock()
_cache = {}
_saldos = {}   # chave -> saldo da última consulta do catálogo
_em_uso = set()


class ErroRL(Exception):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.msg, self.status = msg, status


def _chamar(chave, acao, corpo=None, timeout=20):
    try:
        r = requests.post(f'{URL}/{acao}', headers={'X-Api-Key': chave}, json=corpo or {},
                          timeout=timeout, allow_redirects=False)
        dados = r.json()
    except (requests.RequestException, ValueError):
        raise ErroRL('Não foi possível falar com a RL STORE. Tente de novo em alguns minutos.')
    if r.status_code != 200 or not isinstance(dados, dict):
        padrao = {401: 'A RL STORE recusou a chave. Confira se copiou a chave inteira.',
                  403: 'A sua conta de revenda está desativada na RL STORE. Fale com o suporte deles.',
                  429: 'Muitas consultas na RL STORE. Espere alguns segundos.'}
        detalhe = str(dados.get('erro') or '')[:200] if isinstance(dados, dict) else ''
        raise ErroRL(padrao.get(r.status_code) or detalhe or 'A RL STORE respondeu com erro.',
                     r.status_code)
    return dados


def saldo(chave):
    try:
        return float(_chamar(chave, 'saldo')['saldo'])
    except (KeyError, TypeError, ValueError):
        raise ErroRL('A RL STORE devolveu um saldo inválido.')


def produtos(chave):
    """Catálogo no formato que o bot já usa ('valor' = custo do dono do bot)."""
    lista = _chamar(chave, 'catalogo').get('produtos')
    if not isinstance(lista, list):
        raise ErroRL('A RL STORE devolveu um catálogo inválido.')
    saida = []
    for p in lista:
        try:
            # A vitrine cria uma linha por unidade: 999 basta e não pesa em produto "ilimitado".
            nome, custo, estoque = p['nome'], float(p['custo']), min(int(p['estoque']), 999)
            duracao = int(p.get('duracao') or 30)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if isinstance(nome, str) and nome.strip() and custo > 0 and estoque > 0:
            saida.append({'nome': nome, 'valor': custo, 'stock': estoque, 'duracao': duracao,
                          'descricao': str(p.get('descricao') or '')})
    return saida


def testar(chave):
    return {'saldo': saldo(chave), 'produtos': len(produtos(chave))}


def estoque(chave):
    """Catálogo com cache de 1 minuto. 'sem_saldo' marca o que o saldo na RL não paga: aparece na loja,
    mas a venda é recusada sem cobrar o cliente e o dono é avisado."""
    with _lock:
        agora = time.time()
        atual = _cache.get(chave)
        if atual and agora - atual[0] < CACHE_SEG:
            return [dict(p) for p in atual[1]]
        try:
            lista, disponivel = produtos(chave), saldo(chave)
        except ErroRL:
            if atual and agora - atual[0] < CACHE_FALHA_SEG:
                return [dict(p) for p in atual[1]]
            _saldos.pop(chave, None)
            raise
        for p in lista:
            p['sem_saldo'] = disponivel + 0.001 < p['valor']
        _cache[chave], _saldos[chave] = (agora, lista), disponivel
        return [dict(p) for p in lista]


def ultimo_saldo(chave):
    """Saldo visto por estoque(); None se a RL não respondeu."""
    return _saldos.get(chave)


def _ler_pendentes():
    try:
        with open(PENDENTES, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _salvar_pendentes(dados):
    os.makedirs(os.path.dirname(PENDENTES), exist_ok=True)
    with open(PENDENTES + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(dados, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(PENDENTES + '.tmp', PENDENTES)


def _abrir_pedido(nome):
    """(número, reaproveitado): retoma um pedido sem resposta deste produto ou cria um novo."""
    with _lock:
        dados, agora = _ler_pendentes(), time.time()
        for pedido, info in dados.items():
            if info['nome'] == nome and pedido not in _em_uso and agora - info['ts'] < VALIDADE_PEDIDO:
                _em_uso.add(pedido)
                return pedido, True
        pedido = 'bot-' + uuid.uuid4().hex
        dados[pedido] = {'nome': nome, 'ts': agora}
        _salvar_pendentes(dados)
        _em_uso.add(pedido)
        return pedido, False


def _fechar_pedido(pedido):
    with _lock:
        dados = _ler_pendentes()
        if dados.pop(pedido, None):
            _salvar_pendentes(dados)


def comprar(chave, servico):
    """Compra 1 unidade. Devolve o acesso, None se esgotou, ou levanta ErroRL."""
    procurado = str(servico).strip().casefold()
    nome = next((p['nome'] for p in estoque(chave) if p['nome'].strip().casefold() == procurado), None)
    if nome is None:
        return None
    pedido, incerto = _abrir_pedido(nome)
    try:
        for tentativa in (1, 2):
            try:
                r = _chamar(chave, 'comprar', {'pedido_id': pedido, 'itens': [{'nome': nome, 'qtd': 1}]},
                            timeout=60)
                break
            except ErroRL as erro:
                if erro.status in RECUSAS or (erro.status in (401, 403, 429) and not incerto):
                    _fechar_pedido(pedido)
                    if erro.status in (404, 409):
                        return None
                    raise
                incerto = True
                if tentativa == 2:
                    raise
                time.sleep(3)
        entregues = r.get('entregues')
        if not isinstance(entregues, list):
            raise ErroRL('A RL STORE devolveu uma compra inválida.')
        _fechar_pedido(pedido)
        if not entregues:
            return None
        a = entregues[0]
        descricao = str(a.get('descricao') or '')
        if a.get('purchase_id'):
            descricao = f'{descricao}\nCódigo da compra: {a["purchase_id"]}'.strip()
        return {'nome': nome, 'valor': float(a.get('custo') or 0), 'email': str(a.get('email') or ''),
                'senha': str(a.get('senha') or ''), 'descricao': descricao,
                'duracao': int(a.get('duracao') or 30)}
    finally:
        with _lock:
            _em_uso.discard(pedido)
            _cache.pop(chave, None)   # saldo e estoque mudaram


_avisos = {}


def avisar_dono(token, dono_id, erro):
    """Falta de saldo ou chave recusada só o dono resolve: avisa no Telegram, no máximo 1 vez por hora."""
    if erro.status not in (401, 402, 403) or time.time() - _avisos.get(erro.status, 0) < 3600:
        return
    _avisos[erro.status] = time.time()
    try:
        requests.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=10, json={
            'chat_id': dono_id, 'text': '⚠️ Uma venda não foi concluída pela RL STORE.\n\n' + erro.msg
            + '\n\nO cliente não foi cobrado.'})
    except requests.RequestException:
        pass
