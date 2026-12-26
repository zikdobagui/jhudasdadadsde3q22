"""Área de revenda: preferências por conta e solicitações de aluguel sem tokens."""
import json
import re
import sqlite3
import time
import threading
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

LOCK = threading.RLock()
BASE = Path(__file__).resolve().parent


def calcular_preco(custo, regra):
    custo = Decimal(str(custo))
    if not isinstance(regra, dict):
        regra = {'modo': 'fixo', 'valor': regra}
    valor = Decimal(str(regra['valor']))
    if regra['modo'] == 'percentual':
        preco = custo * (1 + valor / 100)
    elif regra['modo'] == 'acrescimo':
        preco = custo + valor
    else:
        preco = valor
    return float(max(custo, preco).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def _iniciar(w):
    w._escrever('CREATE TABLE IF NOT EXISTS site_revenda '
                '(uid INTEGER PRIMARY KEY, dados TEXT NOT NULL)')


def _ler(w, uid):
    _iniciar(w)
    row = w.G['database']._connect().execute(
        'SELECT dados FROM site_revenda WHERE uid=?', (int(uid),)).fetchone()
    return json.loads(row['dados']) if row else {'loja': '', 'precos': {}, 'aluguel': None}


def _salvar(w, uid, dados):
    w._escrever('INSERT INTO site_revenda(uid,dados) VALUES (?,?) '
                'ON CONFLICT(uid) DO UPDATE SET dados=excluded.dados',
                (int(uid), json.dumps(dados, ensure_ascii=False)))


def _bots(uid):
    """Só metadados públicos dos bots pertencentes à conta autenticada."""
    arquivo = BASE / 'bot_pai' / 'data' / 'bots.json'
    bots = []
    if arquivo.exists():
        with arquivo.open(encoding='utf-8-sig') as f:
            bots = json.load(f)
    saida = [{**{k: bot.get(k, '') for k in ('id', 'name', 'username', 'status', 'expires_at')},
              'expira_em': None, 'dias_restantes': None, 'online': None, 'painel_url': ''}
             for bot in bots if str(bot.get('owner_id')) == str(uid)]
    banco = BASE / 'database' / 'botpai.db'
    if banco.exists():
        from botpai_servidor import _data, esta_online
        con = sqlite3.connect(banco.as_uri() + '?mode=ro', uri=True)
        con.row_factory = sqlite3.Row
        try:
            colunas = {c['name'] for c in con.execute('PRAGMA table_info(bots)')}
            filtro = ' AND dono_verificado=1' if 'dono_verificado' in colunas else ''
            agora = time.time()
            for row in con.execute('SELECT * FROM bots WHERE dono_id=? AND apagado_em IS NULL' + filtro, (str(uid),)):
                try:
                    online = esta_online(row, agora)
                except (KeyError, IndexError, TypeError, ValueError):
                    online = None
                saida.append({'id': row['id'], 'name': row['nome_loja'], 'username': row['username'],
                              'status': 'Licença ativa' if row['expira_em'] > agora else 'Licença vencida',
                              'expires_at': _data(row['expira_em']),
                              'expira_em': row['expira_em'],
                              'dias_restantes': round(max(0, row['expira_em'] - agora) / 86400, 1),
                              'online': online,
                              'painel_url': f'/botpai#id={row["id"]}&dono=1'})
        finally:
            con.close()
    return saida


def tratar(w, rota, d, u):
    with LOCK:
        dados = _ler(w, u.id)
        if rota == '/api/revenda/regra-geral':
            modo = d.get('modo')
            try:
                valor = Decimal(str(d.get('valor', '')).replace(',', '.'))
                if (modo not in ('percentual', 'acrescimo') or not valor.is_finite()
                        or valor < 0 or valor > (10000 if modo == 'percentual' else 100000)):
                    raise ValueError()
                valor = valor.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            except (InvalidOperation, ValueError):
                raise w.Erro('Informe uma porcentagem de 0 a 10000% ou lucro fixo de R$ 0 a R$ 100000.')
            dados['regra_geral'] = {'modo': modo, 'valor': float(valor)}
            dados['ajustes'] = {}
            _salvar(w, u.id, dados)
            return {'ok': True, 'regra_geral': dados['regra_geral']}
        if rota == '/api/revenda/configurar':
            nome = str(d.get('loja') or '').strip()
            if not 2 <= len(nome) <= 60:
                raise w.Erro('O nome da loja deve ter entre 2 e 60 caracteres.')
            dados['loja'] = nome
            _salvar(w, u.id, dados)
            return {'ok': True}
        if rota == '/api/revenda/preco':
            if (dados.get('regra_geral') or {}).get('modo') == 'percentual':
                raise w.Erro('Com porcentagem sobre o custo, o preço individual fica bloqueado. '
                             'Aplique o lucro fixo por produto para definir cada preço.', 409)
            nome = str(d.get('nome') or '')
            produto = next((p for p in w._catalogo() if p['nome'] == nome), None)
            if not produto:
                raise w.Erro('Produto indisponível. Atualize o catálogo.', 409)
            try:
                modo = d.get('modo', 'fixo')
                valor = Decimal(str(d.get('preco', '')).replace(',', '.'))
                custo = Decimal(str(produto['preco']))
                if (modo not in ('fixo', 'percentual') or not valor.is_finite() or valor < 0
                        or valor > (10000 if modo == 'percentual' else 100000)
                        or (modo == 'fixo' and valor < custo)):
                    raise ValueError()
                valor = valor.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            except (InvalidOperation, ValueError):
                raise w.Erro('Informe um preço fixo igual ou maior que o custo, ou uma margem de 0 a 10000%.')
            regra = {'modo': modo, 'valor': float(valor)}
            preco = calcular_preco(custo, regra)
            # 'ajustes' valem sobre a regra geral; 'precos' antigos, que ela já substituiu, não voltam.
            dados.setdefault('ajustes' if dados.get('regra_geral') else 'precos', {})[nome] = regra
            _salvar(w, u.id, dados)
            return {'ok': True, 'preco': float(preco)}
        if rota == '/api/revenda/alugar':
            loja = str(d.get('loja') or dados.get('loja') or '').strip()
            username = str(d.get('username') or '').strip().lstrip('@')
            if not 2 <= len(loja) <= 60:
                raise w.Erro('Informe o nome da loja (2 a 60 caracteres).')
            if username and not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', username):
                raise w.Erro('Informe o usuário do bot, como @minhaloja_bot. Não envie o token.')
            if (dados.get('aluguel') or {}).get('status') in ('pendente', 'em_contato'):
                return {'ok': True, 'solicitacao': dados['aluguel']}
            from datetime import datetime, timezone
            dados['loja'] = loja
            dados['aluguel'] = {'status': 'pendente', 'loja': loja, 'username': username,
                                 'criado_em': datetime.now(timezone.utc).isoformat()}
            _salvar(w, u.id, dados)
            # O painel administrativo consulta a mesma tabela; não há cobrança aqui.
            return {'ok': True, 'solicitacao': dados['aluguel']}
        if rota != '/api/revenda':
            raise w.Erro('Rota inexistente.', 404)
        produtos = []
        for p in w._catalogo():
            custo = float(p['preco'])
            if dados.get('regra_geral'):
                regra = dados['regra_geral']
                if regra['modo'] == 'acrescimo':
                    regra = dados.get('ajustes', {}).get(p['nome'], regra)
            else:
                regra = dados.get('precos', {}).get(p['nome'], custo)
            if not isinstance(regra, dict):
                regra = {'modo': 'fixo', 'valor': regra}
            preco = calcular_preco(custo, regra)
            produtos.append({k: p.get(k) for k in ('nome', 'descricao', 'estoque', 'img', 'duracao')})
            produtos[-1].update(custo=custo, preco=preco, margem=round(preco - custo, 2),
                                modo=regra['modo'], valor_regra=regra['valor'])
        user = w.G['database'].load_user_data(u.id) or {}
        compras = [{'nome': str(c.get('servico') or c.get('produto') or ''),
                    'valor': c.get('valor', 0), 'data': str(c.get('data') or '')}
                   for c in reversed((user.get('compras') or [])[-30:])]
        try:
            bots, bots_disponiveis = _bots(u.id), True
        except (OSError, ValueError, TypeError, sqlite3.Error):
            bots, bots_disponiveis = [], False
        import admin_painel
        papel, perms = admin_painel.acesso(w.G, w._cfg(), u)   # equipe com "revenda" também vê as solicitações
        return {'admin': papel == 'admin' or (papel == 'equipe' and 'revenda' in perms),
                'nome': u.nome, 'loja': dados.get('loja', ''), 'saldo': w.G['api'].InfoUser.saldo(u.id),
                'regra_geral': dados.get('regra_geral'),
                'produtos': produtos, 'compras': compras, 'bots': bots,
                'bots_disponiveis': bots_disponiveis, 'aluguel': dados.get('aluguel'),
                'suporte': w._suporte()}


def solicitacoes(w):
    _iniciar(w)
    rows = w.G['database']._connect().execute('SELECT uid,dados FROM site_revenda').fetchall()
    saida = []
    for row in rows:
        d = json.loads(row['dados'])
        if d.get('aluguel'):
            saida.append({'uid': row['uid'], **d['aluguel']})
    return saida


def atualizar_solicitacao(w, uid, status):
    if status not in ('em_contato', 'concluido', 'cancelado'):
        raise w.Erro('Status inválido.')
    with LOCK:
        dados = _ler(w, uid)
        if not dados.get('aluguel'):
            raise w.Erro('Solicitação não encontrada.', 404)
        dados['aluguel']['status'] = status
        _salvar(w, uid, dados)
    return {'ok': True}
