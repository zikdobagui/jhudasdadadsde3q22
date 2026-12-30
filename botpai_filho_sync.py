# -*- coding: utf-8 -*-
"""Bot filho <-> painel do Bot Pai: clientes e comandos remotos.

Roda só no bot filho (BOTPAI_FILHO=1). A cada `intervalo` segundos manda para
<api_url>/api/botpai/filho-sync os resultados dos comandos já executados e, no máximo
a cada 60 s (ou logo depois de um pedido de "sincronizar"), o resumo e a lista de clientes.
A resposta traz os comandos que o dono mandou pelo painel: mensagem, saldo, banir,
desbanir, sincronizar e evento (Ano-Novo, caixa surpresa e SAC, via eventos_loja).
O retrato do eventos_loja.estado() sobe como `eventos` quando muda, a cada 60 s e logo
depois de um comando `evento`.
"""
import base64
import hashlib
import json
import os
import threading
import time
from datetime import datetime, timedelta

import pytz

import coupons
import envio_imagem
import promocoes_automaticas

ROTA = '/api/botpai/filho-sync'
INTERVALO_PADRAO = 15
SNAPSHOT_SEG = 60
EVENTOS_SEG = 60
PRECOS_SEG = 120   # consulta o estoque para a aba Catálogo e preços
EVENTOS_MAX_BYTES = 900_000  # o servidor ignora retratos acima de 1 MB
MAX_CLIENTES = 5000
MSGS_POR_SEGUNDO = 20
FUSO = pytz.timezone('America/Sao_Paulo')


def _cupons_painel():
    try:
        return coupons.listar_cupons(incluir_inativos=True)[:200]
    except Exception as erro:
        _log(f'falha ao ler os cupons ({type(erro).__name__}).')
        return []


def _promocoes_painel():
    try:
        return promocoes_automaticas.estado()
    except Exception as erro:
        _log(f'falha ao ler as promoções automáticas ({type(erro).__name__}).')
        return None


CAMPOS_PROMOCOES = ('ativo', 'texto', 'conteudo', 'intervalo_min_minutos', 'intervalo_max_minutos',
                    'limite_diario', 'intervalo_cliente_horas', 'hora_inicio', 'hora_fim')


def _log(texto):
    print(f'[BOTPAI SYNC] {texto}', flush=True)


def loja_porta():
    """Porta interna (127.0.0.1) da loja web deste filho, definida pelo site_ponte; None se a loja não subiu."""
    try:
        porta = int(os.environ.get('BOTPAI_LOJA_PORTA') or 0)
    except ValueError:
        return None
    return porta if 1024 <= porta <= 65535 else None


def _licenca(caminho='licenca.json'):
    try:
        with open(caminho, encoding='utf-8-sig') as f:
            d = json.load(f)
        return d if all(d.get(k) for k in ('api_url', 'bot_id', 'segredo', 'runner_id')) else None
    except Exception:
        return None


def _valor(v):
    try:
        numero = float(str(v).replace('R$', '').replace(',', '.').strip())
        return numero if numero == numero and abs(numero) < 1e9 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _data_compra(texto):
    """'16/08/2026 às 21:34:54' (hora local da máquina, igual ao central.ViewTime) -> timestamp."""
    texto = str(texto or '').replace('às', ' ').replace(' as ', ' ')
    try:
        return time.mktime(datetime.strptime(' '.join(texto.split()), '%d/%m/%Y %H:%M:%S').timetuple())
    except (ValueError, OverflowError):
        return None


class _Cache:
    """Lê database/users/*.json só quando o arquivo mudou (lojas com milhares de clientes)."""

    def __init__(self, pasta):
        self.pasta, self.itens = pasta, {}
        self.trava = threading.Lock()

    def ler(self):
        with self.trava:  # o envio em massa roda em outra thread
            return self._ler()

    def _ler(self):
        try:
            nomes = [n for n in os.listdir(self.pasta) if n.endswith('.json')]
        except OSError:
            return []
        vistos = set(nomes)
        for nome in list(self.itens):
            if nome not in vistos:
                self.itens.pop(nome, None)
        saida = []
        for nome in nomes:
            caminho = os.path.join(self.pasta, nome)
            try:
                st = os.stat(caminho)
                marca = (st.st_mtime_ns, st.st_size)
                item = self.itens.get(nome)
                if not item or item[0] != marca:
                    with open(caminho, encoding='utf-8') as f:
                        item = (marca, self._resumir(json.load(f), nome[:-5]))
                    self.itens[nome] = item
                if item[1]:
                    saida.append(item[1])
            except (OSError, ValueError):
                continue
        return saida

    @staticmethod
    def _resumir(u, uid):
        if not isinstance(u, dict):
            return None
        uid = str(u.get('id') or uid)
        if not uid.lstrip('-').isdigit():
            return None
        username = str(u.get('username') or '').strip().lstrip('@')
        if username == f'User{uid}':
            username = ''
        nome = ' '.join(filter(None, (str(u.get('first_name') or '').strip(), str(u.get('last_name') or '').strip())))
        vendas = []
        for c in u.get('compras') or []:
            if isinstance(c, dict):
                vendas.append((_data_compra(c.get('data')), _valor(c.get('valor'))))
        datas = [t for t, _ in vendas if t]
        return {'id': uid, 'nome': nome[:80], 'username': username[:40], 'saldo': round(_valor(u.get('saldo')), 2),
                'compras': len(vendas), 'gasto': round(sum(v for _, v in vendas), 2),
                'banido': str(u.get('banned')) == 'True', 'ultima_compra': max(datas) if datas else None,
                '_vendas': vendas}


def montar_snapshot(cache, agora=None):
    agora = agora or time.time()
    hoje = datetime.fromtimestamp(agora, FUSO).replace(hour=0, minute=0, second=0, microsecond=0)
    inicio_hoje = hoje.timestamp()
    inicio_7d = (hoje - timedelta(days=6)).timestamp()
    resumo = {'clientes': 0, 'clientes_7d': 0, 'saldo_total': 0.0, 'vendas_qtd': 0, 'vendas_valor': 0.0,
              'vendas_hoje_qtd': 0, 'vendas_hoje_valor': 0.0, 'vendas_7d_valor': 0.0, 'banidos': 0}
    clientes = []
    for c in cache.ler():
        resumo['clientes'] += 1
        resumo['saldo_total'] += c['saldo']
        resumo['banidos'] += int(c['banido'])
        ativo_7d = False
        for ts, valor in c['_vendas']:
            resumo['vendas_qtd'] += 1
            resumo['vendas_valor'] += valor
            if ts and ts >= inicio_7d:
                resumo['vendas_7d_valor'] += valor
                ativo_7d = True
            if ts and ts >= inicio_hoje:
                resumo['vendas_hoje_qtd'] += 1
                resumo['vendas_hoje_valor'] += valor
        resumo['clientes_7d'] += int(ativo_7d)  # clientes que compraram nos últimos 7 dias
        clientes.append({k: v for k, v in c.items() if k != '_vendas'})
    for k in ('saldo_total', 'vendas_valor', 'vendas_hoje_valor', 'vendas_7d_valor'):
        resumo[k] = round(resumo[k], 2)
    clientes.sort(key=lambda c: c['gasto'], reverse=True)
    return resumo, clientes[:MAX_CLIENTES]


class Sincronizador:
    def __init__(self, bot, lic, database=None, api=None, post=None, pasta_usuarios=None, dormir=time.sleep,
                 eventos=None):
        """eventos: módulo eventos_loja (None = importa na hora de usar; False = desativado)."""
        if database is None:
            import database
        if api is None:
            import central as api
        if post is None:
            import requests
            post = requests.post
        self.bot, self.lic, self.db, self.api, self.post, self.dormir = bot, lic, database, api, post, dormir
        self.cache = _Cache(pasta_usuarios or getattr(database, 'USER_DATA_DIR', 'database/users'))
        self.lock = threading.Lock()
        self.resultados = []
        self.executados = set()
        self.ultimo_snapshot = 0.0
        self.forcar_snapshot = True
        self.intervalo = INTERVALO_PADRAO
        self.falhas = 0
        self._eventos = eventos
        self.eventos_hash = None
        self.ultimo_eventos = 0.0
        self.forcar_eventos = False
        self.precos, self.ultimo_precos = None, 0.0

    # ---------------------------------------------------------------- eventos (Ano-Novo, caixa, SAC)
    def _modulo_eventos(self):
        if self._eventos is None:
            try:
                import eventos_loja
                self._eventos = eventos_loja
            except Exception as erro:
                _log(f'eventos_loja indisponível ({type(erro).__name__}); Ano-Novo/SAC fora do painel.')
                self._eventos = False
        return self._eventos or None

    def _precos_painel(self, agora):
        """Catálogo com os preços deste bot. Se o estoque falhar, mantém a última lista e avisa."""
        logins = getattr(self.api, 'ControleLogins', None)
        if logins is None:
            return None
        if self.precos is None or agora - self.ultimo_precos >= PRECOS_SEG:
            self.ultimo_precos = agora
            try:
                self.precos = logins.catalogo_precos()
            except Exception as erro:
                _log(f'falha ao ler os preços ({type(erro).__name__}).')
                self.precos = {**(self.precos or {'central': True, 'regra': None, 'itens': []}),
                               'erro': 'O estoque não respondeu agora. O bot tenta de novo em 2 minutos.'}
        return self.precos

    def _retrato_eventos(self, agora):
        """(json, hash) do eventos_loja.estado() quando é hora de mandar; senão None."""
        mod = self._modulo_eventos()
        if mod is None:
            return None
        try:
            precos = self._precos_painel(agora)
            extra = {'precos': precos} if precos else {}
            estado = mod.estado()
            estado.update(extra)
            estado['cupons'] = _cupons_painel()
            estado['promocoes'] = _promocoes_painel()
            texto = json.dumps(estado, ensure_ascii=False, sort_keys=True, default=str)
            if len(texto.encode('utf-8')) > EVENTOS_MAX_BYTES:
                estado = mod.estado(limite=50)
                estado.update(extra)
                estado['cupons'] = _cupons_painel()[:50]
                estado['promocoes'] = _promocoes_painel()
                texto = json.dumps(estado, ensure_ascii=False, sort_keys=True, default=str)
                if len(texto.encode('utf-8')) > EVENTOS_MAX_BYTES:
                    return None
        except Exception as erro:
            _log(f'falha ao ler os eventos ({type(erro).__name__}).')
            return None
        marca = hashlib.sha1(texto.encode('utf-8')).hexdigest()
        if self.forcar_eventos or marca != self.eventos_hash or agora - self.ultimo_eventos >= EVENTOS_SEG:
            return texto, marca
        return None

    def _evento(self, cid, dados):
        mod = self._modulo_eventos()
        if mod is None:
            return self._resultado(cid, 'erro', {'erro': 'Este bot ainda não tem Ano-Novo/SAC. Atualize o bot.'})
        acao = str(dados.get('acao') or '')
        params = dados.get('dados') if isinstance(dados.get('dados'), dict) else {}
        if acao in ('cupom_criar', 'cupom_desativar'):
            return self._cupom(cid, acao, params)
        if acao == 'promocoes_salvar':
            return self._promocoes(cid, params)
        if acao in ('preco_regra', 'preco_salvar'):
            return self._preco(cid, acao, params)
        erro_evento = getattr(mod, 'ErroEvento', None)
        try:
            resultado = mod.acao(acao, params, autor='painel')
        except Exception as erro:
            if erro_evento is not None and isinstance(erro, erro_evento):
                msg = str(getattr(erro, 'msg', '') or erro or 'Ação recusada.')
                return self._resultado(cid, 'erro', {'erro': msg[:300]})
            _log(f'falha no evento {acao[:30]} ({type(erro).__name__}: {str(erro)[:120]}).')
            return self._resultado(cid, 'erro', {'erro': 'Falha ao executar no bot. Tente de novo.'})
        finally:
            self.forcar_eventos = True  # o painel recebe o estado novo junto com o resultado
        # Só valores simples sobem no resultado; o estado completo vai no retrato `eventos`.
        extra = {k: v for k, v in (resultado or {}).items()
                 if isinstance(v, (str, int, float, bool)) or v is None} if isinstance(resultado, dict) else {}
        self._resultado(cid, 'feito', {'ok': True, **extra})

    def _cupom(self, cid, acao, params):
        """Cupons ficam no database/coupons.db deste bot filho; o painel só manda a ação."""
        try:
            if acao == 'cupom_criar':
                coupons.criar_cupom(
                    params.get('codigo'), params.get('valor'), params.get('descricao') or '',
                    percentual=bool(params.get('percentual')),
                    valor_maximo=params.get('valor_maximo') or None,
                    usos_maximos=params.get('usos_maximos') or None,
                    usos_por_cliente=params.get('usos_por_cliente') or None,
                    dias_validade=params.get('dias_validade') or None)
            elif not coupons.desativar_cupom(params.get('codigo')):
                return self._resultado(cid, 'erro', {'erro': 'Cupom não encontrado ou já desativado.'})
        except (ValueError, TypeError) as erro:
            return self._resultado(cid, 'erro', {'erro': str(erro)[:300] or 'Dados do cupom inválidos.'})
        except Exception as erro:
            _log(f'falha no cupom {acao} ({type(erro).__name__}: {str(erro)[:120]}).')
            return self._resultado(cid, 'erro', {'erro': 'Falha ao salvar o cupom no bot. Tente de novo.'})
        finally:
            self.forcar_eventos = True
        self._resultado(cid, 'feito', {'ok': True})

    def _promocoes(self, cid, params):
        """Promoções automáticas ficam em settings/ e database/ deste bot filho."""
        try:
            promocoes_automaticas.salvar_config({k: params[k] for k in CAMPOS_PROMOCOES if k in params})
        except (ValueError, TypeError) as erro:
            return self._resultado(cid, 'erro', {'erro': str(erro)[:300] or 'Configuração inválida.'})
        except Exception as erro:
            _log(f'falha ao salvar promoções ({type(erro).__name__}: {str(erro)[:120]}).')
            return self._resultado(cid, 'erro', {'erro': 'Falha ao salvar as promoções no bot. Tente de novo.'})
        finally:
            self.forcar_eventos = True
        self._resultado(cid, 'feito', {'ok': True})

    def _preco(self, cid, acao, params):
        """Preços ficam no database/price_overrides.json deste bot filho: nenhum bot vê os do outro."""
        logins = self.api.ControleLogins
        try:
            if acao == 'preco_regra':
                logins.salvar_regra_de_preco(params.get('modo'), params.get('valor'), params.get('substituir') is True)
            else:
                logins.salvar_preco_do_produto(params.get('nome'), params.get('modo'), params.get('valor'))
        except (ValueError, TypeError) as erro:
            return self._resultado(cid, 'erro', {'erro': str(erro)[:300] or 'Preço inválido.'})
        except Exception as erro:
            _log(f'falha ao salvar preço ({type(erro).__name__}: {str(erro)[:120]}).')
            return self._resultado(cid, 'erro', {'erro': 'O estoque não respondeu e o preço não foi salvo. Tente de novo.'})
        finally:
            self.ultimo_precos, self.forcar_eventos = 0.0, True
        self._resultado(cid, 'feito', {'ok': True})

    # ---------------------------------------------------------------- rede
    def ciclo(self):
        """Uma ida e volta ao site. Devolve quantos segundos esperar até a próxima."""
        corpo = {k: self.lic[k] for k in ('bot_id', 'segredo', 'runner_id')}
        corpo['loja_porta'] = loja_porta() or 0  # 0 = loja desligada: o Pai esquece a porta antiga
        with self.lock:
            enviando = list(self.resultados)
        if enviando:
            corpo['resultados'] = enviando
        agora = time.time()
        snapshot = self.forcar_snapshot or agora - self.ultimo_snapshot >= SNAPSHOT_SEG
        if snapshot:
            corpo['resumo'], corpo['clientes'] = montar_snapshot(self.cache, agora)
        retrato = self._retrato_eventos(agora)
        if retrato:
            corpo['eventos'] = json.loads(retrato[0])
        try:
            r = self.post(str(self.lic['api_url']).rstrip('/') + ROTA, json=corpo, timeout=(5, 30))
            if r.status_code != 200:
                raise RuntimeError(f'HTTP {r.status_code}')
            dados = r.json() or {}
            if not dados.get('ok'):
                raise RuntimeError('resposta recusada')
        except Exception as erro:
            self.falhas += 1
            espera = min(self.intervalo * (2 ** min(self.falhas, 5)), 300)
            _log(f'falha ao sincronizar ({type(erro).__name__}: {str(erro)[:60]}). Nova tentativa em {espera:.0f}s.')
            return espera
        self.falhas = 0
        with self.lock:
            self.resultados = [r for r in self.resultados if r not in enviando]
        if snapshot:
            self.ultimo_snapshot, self.forcar_snapshot = agora, False
        if retrato:
            self.eventos_hash, self.ultimo_eventos, self.forcar_eventos = retrato[1], agora, False
        try:
            self.intervalo = max(5, min(int(dados.get('intervalo') or INTERVALO_PADRAO), 300))
        except (TypeError, ValueError):
            self.intervalo = INTERVALO_PADRAO
        for cmd in dados.get('comandos') or []:
            if isinstance(cmd, dict):
                self.executar(cmd)
        return 1 if self.forcar_snapshot or self.forcar_eventos else self.intervalo

    def rodar(self):
        self.dormir(5)  # deixa o bot terminar de subir
        while True:
            try:
                espera = self.ciclo()
            except Exception as erro:  # nunca derruba a thread
                _log(f'erro inesperado ({type(erro).__name__}).')
                espera = 60
            self.dormir(espera)

    # ---------------------------------------------------------------- comandos
    def _resultado(self, cid, status, resultado):
        with self.lock:
            self.resultados.append({'id': cid, 'status': status, 'resultado': resultado})

    def executar(self, cmd):
        cid, tipo = cmd.get('id'), cmd.get('tipo')
        dados = cmd.get('dados') if isinstance(cmd.get('dados'), dict) else {}
        if cid in self.executados:
            return
        self.executados.add(cid)
        try:
            if tipo == 'sincronizar':
                self.forcar_snapshot = True
                self._resultado(cid, 'feito', {})
            elif tipo == 'mensagem':
                if dados.get('alvo') == 'todos':
                    threading.Thread(target=self._broadcast, args=(cid, dados), daemon=True).start()
                else:
                    self._mensagem_cliente(cid, dados)
            elif tipo == 'saldo':
                self._saldo(cid, dados)
            elif tipo in ('banir', 'desbanir'):
                self._ban(cid, tipo, dados)
            elif tipo == 'evento':
                self._evento(cid, dados)
            else:
                self._resultado(cid, 'erro', {'erro': 'Comando desconhecido.'})
        except Exception as erro:
            self._resultado(cid, 'erro', {'erro': f'Falha ao executar ({type(erro).__name__}).'})

    def _usuario(self, uid):
        uid = str(uid or '').strip()
        return (uid, self.db.load_user_data(uid)) if uid.isdigit() else (uid, None)

    def _saldo(self, cid, dados):
        uid, user = self._usuario(dados.get('user_id'))
        if not user:
            return self._resultado(cid, 'erro', {'erro': 'Cliente não encontrado.'})
        valor = float(dados.get('valor') or 0)
        if not 0 < abs(valor) <= 100000:
            return self._resultado(cid, 'erro', {'erro': 'Valor inválido.'})
        if not self.db.update_user_balance(uid, valor):
            return self._resultado(cid, 'erro', {'erro': 'Cliente não encontrado.'})
        self.forcar_snapshot = True
        self._resultado(cid, 'feito', {'saldo': round(float(self.api.InfoUser.saldo(uid)), 2)})

    def _ban(self, cid, tipo, dados):
        uid, user = self._usuario(dados.get('user_id'))
        if not user:
            return self._resultado(cid, 'erro', {'erro': 'Cliente não encontrado.'})
        trava = getattr(self.db, '_virtualpay_lock', None) or threading.Lock()
        with trava:  # mesma trava das gravações de saldo do database.py
            if tipo == 'banir':
                self.api.InfoUser.dar_ban(uid)
            else:
                self.api.InfoUser.tirar_ban(uid)
        self.forcar_snapshot = True
        self._resultado(cid, 'feito', {'banido': tipo == 'banir'})

    def _markup(self, dados):
        if not dados.get('botao_texto') or not dados.get('botao_url'):
            return None
        from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton(dados['botao_texto'], url=dados['botao_url']))
        return markup

    def _preparar(self, dados):
        imagem = base64.b64decode(dados['imagem']) if isinstance(dados.get('imagem'), str) else None
        if 'imagem' in dados and not imagem:
            raise ValueError('imagem ausente')   # nunca manda o aviso pela metade
        return envio_imagem.Mensagem(self.bot, dados.get('texto'), self._markup(dados), imagem, self.dormir)

    def _enviar(self, uid, mensagem):
        try:
            mensagem.enviar(uid)
            return True
        except Exception:
            return False

    def _mensagem_cliente(self, cid, dados):
        uid, user = self._usuario(dados.get('user_id'))
        if not user:
            return self._resultado(cid, 'erro', {'erro': 'Cliente não encontrado.'})
        if str(user.get('banned')) == 'True':
            return self._resultado(cid, 'erro', {'erro': 'Cliente está banido.'})
        ok = self._enviar(uid, self._preparar(dados))
        self._resultado(cid, 'feito' if ok else 'erro',
                        {'enviados': int(ok), 'falhas': int(not ok), 'total': 1,
                         **({} if ok else {'erro': 'O Telegram recusou (o cliente pode ter bloqueado o bot).'})})

    def _broadcast(self, cid, dados):
        try:
            alvos = [c['id'] for c in self.cache.ler() if not c['banido']]
            mensagem = self._preparar(dados)
            enviados = falhas = 0
            for uid in alvos:
                inicio = time.time()
                if self._enviar(uid, mensagem):
                    enviados += 1
                else:
                    falhas += 1
                resto = 1 / MSGS_POR_SEGUNDO - (time.time() - inicio)
                if resto > 0:
                    self.dormir(resto)
            self._resultado(cid, 'feito', {'enviados': enviados, 'falhas': falhas, 'total': len(alvos)})
        except Exception as erro:
            self._resultado(cid, 'erro', {'erro': f'Falha no envio ({type(erro).__name__}).'})


_iniciado = False


def iniciar(bot):
    """Chamado pelo bot.py quando BOTPAI_FILHO=1. Sem licenca.json, não faz nada."""
    global _iniciado
    if _iniciado:
        return None
    lic = _licenca()
    if not lic:
        _log('licenca.json ausente; sincronização com o painel desativada.')
        return None
    _iniciado = True
    sinc = Sincronizador(bot, lic)
    threading.Thread(target=sinc.rodar, name='botpai-filho-sync', daemon=True).start()
    return sinc
