"""Equipe com permissões nos bots filhos: cadastro no Pai, autorização no painel /botpai, login por código
enviado pelo bot do filho e o menu do /admin do filho (via segredo da licença). SQLite temporário."""
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import botpai_servidor as servidor
import equipe_filho


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cred = Path(self.tmp.name) / 'cred.json'
        cred.write_text(json.dumps({'api-bot': '111111111:' + 'a' * 35, 'botpai_runner_key': 'master-teste'}),
                        encoding='utf-8')
        for name, value in [('DB_PATH', str(Path(self.tmp.name) / 'botpai.db')), ('CRED_PATH', str(cred)),
                            ('_tentativas', {}), ('_codigos_dono', {}), ('_codigos_equipe', {}),
                            ('FOTOS_DIR', str(Path(self.tmp.name) / 'fotos'))]:
            p = patch.object(servidor, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(servidor.requests, 'get', return_value=SimpleNamespace(
            status_code=200, json=lambda: {'ok': True, 'result': {'username': 'loja_teste_bot'}}))
        p.start()
        self.addCleanup(p.stop)
        self.avisos = []
        p = patch.object(servidor, '_avisar', side_effect=lambda *a: self.avisos.append(a))
        p.start()
        self.addCleanup(p.stop)
        self.enviados = []
        p = patch.object(servidor, '_enviar_telegram', side_effect=self._enviar)
        p.start()
        self.addCleanup(p.stop)
        self.runner = {'runner_key': 'master-teste', 'runner_id': 'runner-A-123456789'}

    def _enviar(self, token, chat_id, texto):
        self.enviados.append((token, chat_id, texto))
        return True

    def criar(self, owner=123456789, token_id=222222222):
        keys, _ = servidor.gerar_keys('1d')
        return servidor.resgatar({'key': keys[0], 'token': str(token_id) + ':' + 'b' * 35, 'dono_id': str(owner),
                                  'nome_loja': 'Loja teste', 'estoque_modo': 'proprio'},
                                 'teste', 'https://site.test', usuario_id=owner)

    def dono(self, bot):
        return {'bot_id': bot['bot_id'], 'chave': bot['chave']}

    def licenca(self, bot):
        config = next(b for b in servidor.runner_sync(self.runner, 'https://site.test')['bots']
                      if b['id'] == bot['bot_id'])
        return {'bot_id': bot['bot_id'], 'segredo': config['segredo'], 'runner_id': self.runner['runner_id']}

    def t(self, rota, d, usuario=None, ip='ip'):
        return servidor.tratar('/api/botpai/' + rota, d, ip, 'https://site.test', usuario)

    def status(self, rota, d, usuario=None):
        with self.assertRaises(servidor.ErroBotPai) as erro:
            self.t(rota, d, usuario)
        return erro.exception.status

    def add(self, bot, uid, perms, nome='Maria'):
        return self.t('equipe', {**self.dono(bot), 'op': 'salvar', 'user_id': str(uid), 'nome': nome,
                                 'permissoes': perms})

    def entrar(self, bot, uid):
        self.assertEqual(self.t('equipe-codigo', {'bot_id': bot['bot_id'], 'usuario': str(uid)}), {'ok': True})
        codigo = re.search(r'<code>(\d{6})</code>', self.enviados[-1][2]).group(1)
        r = self.t('equipe-entrar', {'bot_id': bot['bot_id'], 'usuario': str(uid), 'codigo': codigo})
        return {'bot_id': bot['bot_id'], 'equipe_sessao': r['equipe_sessao']}


class CadastroTests(Base):
    def test_crud_valida_e_recusa_o_dono(self):
        bot = self.criar()
        r = self.add(bot, 555000111, ['sac', 'promo'])
        self.assertEqual(r['membro'], {**r['membro'], 'id': 555000111, 'nome': 'Maria', 'permissoes': ['sac', 'promo']})
        self.assertEqual([p['chave'] for p in r['permissoes']], list(equipe_filho.CHAVES))
        self.assertTrue(next(p for p in r['permissoes'] if p['chave'] == 'clients')['sensivel'])
        self.assertIn('equipe=1', r['link'])
        self.assertEqual(self.avisos[-1][1], 555000111)   # aviso pelo bot do filho
        self.assertEqual(self.avisos[-1][0], '222222222:' + 'b' * 35)
        # editar só permissões mantém o nome
        r = self.t('equipe', {**self.dono(bot), 'op': 'salvar', 'user_id': '555000111', 'permissoes': ['clients']})
        self.assertEqual((r['membro']['nome'], r['membro']['permissoes']), ('Maria', ['clients']))
        self.assertEqual(len(r['membros']), 1)
        for ruim in (['license'], ['teamtab'], ['paytab'], ['equipe'], 'sac'):
            with self.assertRaises(servidor.ErroBotPai):
                self.add(bot, 555000222, ruim)
        for uid in ('123456789', 'abc', '0', str(10 ** 13)):
            with self.assertRaises(servidor.ErroBotPai):
                self.add(bot, uid, ['sac'])
        r = self.t('equipe', {**self.dono(bot), 'op': 'remover', 'user_id': '555000111'})
        self.assertTrue(r['removido'])
        self.assertEqual(r['membros'], [])

    def test_limite_de_membros(self):
        bot = self.criar()
        for i in range(equipe_filho.LIMITE_MEMBROS):
            self.add(bot, 600000000 + i, ['sac'])
        with self.assertRaises(servidor.ErroBotPai):
            self.add(bot, 699999999, ['sac'])

    def test_gestao_exige_o_dono(self):
        bot = self.criar()
        self.assertEqual(self.status('equipe', {'bot_id': bot['bot_id'], 'op': 'listar'}), 401)
        self.assertEqual(self.t('equipe', {'bot_id': bot['bot_id'], 'op': 'listar'}, usuario=123456789)['membros'], [])


class AutorizacaoTests(Base):
    def setUp(self):
        super().setUp()
        self.bot = self.criar()
        self.add(self.bot, 555000111, ['sac'])
        self.sac = self.entrar(self.bot, 555000111)

    def test_membro_so_sac(self):
        s = self.sac
        info = self.t('painel', s)
        self.assertEqual(info['papel'], 'equipe')
        self.assertEqual(info['equipe']['permissoes'], ['sac'])
        for campo in ('gateways', 'credenciais_configuradas'):
            self.assertFalse(info[campo])
        self.assertEqual(info['dono_id'], '')
        self.assertIsNone(info['clientes_resumo'])
        self.assertNotIn('admins', info['config'])
        negados = [
            ('clientes', {}), ('comandos', {}), ('comando', {'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'oi'}),
            ('comando', {'tipo': 'saldo', 'user_id': '1234', 'valor': 5}), ('comando', {'tipo': 'banir', 'user_id': '1234'}),
            ('comando', {'tipo': 'evento', 'acao': 'cupom_criar', 'dados': {'codigo': 'X10', 'valor': 10}}),
            ('comando', {'tipo': 'evento', 'acao': 'config', 'dados': {'natal_ativo': True}}),
            ('comando', {'tipo': 'evento', 'acao': 'config', 'dados': {'sac_ativo': True, 'natal_ativo': True}}),
            ('renovar', {'key': 'KEY-AAAA-BBBB-CCCC'}), ('acao', {'acao': 'ligar'}), ('acao', {'acao': 'desligar'}),
            ('editar', {'nome_loja': 'Outra'}), ('editar', {'token': '1:x'}), ('editar', {'dono_id': '555000111'}),
            ('editar', {'config': {'admins': ['555000111']}}), ('editar', {'config': {'canal_log': '-100123'}}),
            ('editar', {'config': {'gateways': {'pushinpay': {'token': 'x'}}}}), ('editar', {'config': {'pix_manual': True}}),
            ('editar', {'config': {'boas_vindas_ativo': False}}), ('editar', {}),
            ('vincular-codigo', {}), ('vincular-confirmar', {'codigo': '123456'}), ('vincular-dono', {}),
            ('equipe', {'op': 'listar'}), ('equipe', {'op': 'salvar', 'user_id': '555000111', 'permissoes': list(equipe_filho.CHAVES)}),
            ('instancia', {'runner_id': 'runner-B-123456789'}),
        ]
        for rota, extra in negados:
            with self.subTest(rota=rota, extra=extra):
                self.assertEqual(self.status(rota, {**s, **extra}), 403)
        # SAC passa
        self.assertIn('eventos', self.t('eventos', s))
        r = self.t('comando', {**s, 'tipo': 'evento', 'acao': 'sac_responder', 'dados': {'id': 3, 'mensagem': 'Olá!'}})
        self.assertTrue(r['ok'])
        self.assertTrue(self.t('comando', {**s, 'tipo': 'evento', 'acao': 'config', 'dados': {'sac_ativo': False}})['ok'])
        # a chave do dono junto com a sessão não vira passe livre
        self.assertEqual(self.status('acao', {**s, 'chave': self.bot['chave'], 'acao': 'desligar'}), 403)
        self.assertEqual(self.t('painel', self.dono(self.bot))['desejado'], 'ligado')
        # permissões continuam lidas a cada pedido
        self.assertEqual(self.t('equipe', {**self.dono(self.bot), 'op': 'listar'})['membros'][0]['permissoes'], ['sac'])

    def test_eventos_recortados_para_o_membro(self):
        segredo = self.licenca(self.bot)
        servidor.filho_sync({**segredo, 'eventos': {'config': {'sac_ativo': True}, 'natal': {'pedidos': []},
                                                    'caixa': {}, 'cupons': [{'codigo': 'X'}], 'sac': {'itens': []},
                                                    'promocoes': {'config': {}}}})
        self.t('comando', {**self.dono(self.bot), 'tipo': 'evento', 'acao': 'cupom_criar',
                           'dados': {'codigo': 'NATAL10', 'valor': 10}})
        self.t('comando', {**self.sac, 'tipo': 'evento', 'acao': 'sac_status', 'dados': {'id': 1, 'status': 'arquivado'}})
        r = self.t('eventos', self.sac)
        self.assertEqual(set(r['eventos']), {'config', 'sac'})
        self.assertEqual([c['resumo'] for c in r['comandos']], [c['resumo'] for c in r['comandos'] if 'upom' not in c['resumo']])
        self.assertEqual(len(r['comandos']), 1)
        self.assertEqual(len(self.t('eventos', self.dono(self.bot))['comandos']), 2)

    def test_outras_permissoes_e_recortes(self):
        self.add(self.bot, 555000333, ['clients', 'store', 'welcome', 'accesstab', 'overview'])
        s = self.entrar(self.bot, 555000333)
        self.assertIn('clientes', self.t('clientes', s))
        self.assertTrue(self.t('comando', {**s, 'tipo': 'saldo', 'user_id': '1234', 'valor': 5})['ok'])
        # não mexe na própria conta
        self.assertEqual(self.status('comando', {**s, 'tipo': 'saldo', 'user_id': '555000333', 'valor': 5}), 403)
        self.assertEqual(self.status('comando', {**s, 'tipo': 'desbanir', 'user_id': '555000333'}), 403)
        self.assertEqual(self.status('comando', {**s, 'tipo': 'mensagem', 'alvo': 'cliente', 'user_id': '1234',
                                                 'texto': 'oi'}), 403)
        self.t('comando', {**self.dono(self.bot), 'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'oi'})
        tipos = [c['tipo'] for c in self.t('comandos', s)['comandos']]
        self.assertEqual(tipos, ['saldo'])
        info = self.t('editar', {**s, 'nome_loja': 'Loja nova', 'config': {'suporte': 'https://t.me/x',
                                                                            'boas_vindas_texto': 'Oi {nome}',
                                                                            'entrada_bot': '@reserva_bot'}})
        self.assertEqual(info['nome_loja'], 'Loja nova')
        self.assertEqual(info['config']['suporte'], 'https://t.me/x')
        self.assertEqual(info['papel'], 'equipe')
        for proibido in ({'estoque_modo': 'central'}, {'hospedagem': 'externa'}, {'config': {'markup_percentual': 5,
                                                                                            'admins': []}}):
            self.assertEqual(self.status('editar', {**s, **proibido}), 403)
        self.assertEqual(self.t('painel', self.dono(self.bot))['estoque_modo'], 'proprio')

    def test_dono_continua_com_tudo(self):
        d = self.dono(self.bot)
        info = self.t('painel', d)
        self.assertNotIn('papel', info)
        self.assertEqual(info['dono_id'], '123456789')
        self.assertIn('clientes', self.t('clientes', d))
        self.assertTrue(self.t('comando', {**d, 'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'oi'})['ok'])
        self.assertEqual(self.t('editar', {**d, 'config': {'admins': ['999999999']}})['config']['admins'], ['999999999'])
        self.assertEqual(self.t('acao', {**d, 'acao': 'desligar'})['desejado'], 'desligado')
        self.assertEqual(self.t('acao', {'bot_id': self.bot['bot_id'], 'acao': 'ligar'}, usuario=123456789)['desejado'],
                         'ligado')

    def test_membro_de_um_bot_nao_acessa_outro(self):
        outro = self.criar(owner=987654321, token_id=333333333)
        alheio = {'bot_id': outro['bot_id'], 'equipe_sessao': self.sac['equipe_sessao']}
        self.assertEqual(self.status('painel', alheio), 401)
        self.assertEqual(self.status('eventos', alheio), 401)

    def test_remover_corta_a_sessao_na_hora(self):
        self.assertTrue(self.t('painel', self.sac))
        self.t('equipe', {**self.dono(self.bot), 'op': 'remover', 'user_id': '555000111'})
        self.assertEqual(self.status('painel', self.sac), 401)
        self.assertEqual(self.status('eventos', self.sac), 401)
        # recadastrar não ressuscita a sessão antiga
        self.add(self.bot, 555000111, ['sac'])
        self.assertEqual(self.status('painel', self.sac), 401)

    def test_desmarcar_permissao_vale_na_hora(self):
        self.t('equipe', {**self.dono(self.bot), 'op': 'salvar', 'user_id': '555000111', 'permissoes': []})
        self.assertEqual(self.status('eventos', self.sac), 403)
        self.assertEqual(self.t('painel', self.sac)['equipe']['permissoes'], [])

    def test_sair(self):
        self.t('equipe-sair', self.sac)
        self.assertEqual(self.status('painel', self.sac), 401)


class LoginTests(Base):
    def setUp(self):
        super().setUp()
        self.bot = self.criar()
        self.add(self.bot, 555000111, ['sac'])

    def test_codigo_vai_pelo_bot_do_filho_e_nao_revela_quem_e_membro(self):
        b = self.bot['bot_id']
        self.assertEqual(self.t('equipe-codigo', {'bot_id': b, 'usuario': '777000111'}), {'ok': True})
        self.assertEqual(self.t('equipe-codigo', {'bot_id': 'BF-00000000', 'usuario': '555000111'}), {'ok': True})
        self.assertEqual(self.enviados, [])
        self.assertEqual(self.t('equipe-codigo', {'bot_id': b, 'usuario': '555000111'}), {'ok': True})
        token, chat, texto = self.enviados[-1]
        self.assertEqual((token, chat), ('222222222:' + 'b' * 35, 555000111))
        self.assertIn('10 minutos', texto)
        # 1 código por minuto
        self.assertEqual(self.status('equipe-codigo', {'bot_id': b, 'usuario': '555000111'}), 429)
        # código guardado só como hash
        codigo = re.search(r'<code>(\d{6})</code>', texto).group(1)
        self.assertNotIn(codigo, json.dumps(servidor._codigos_equipe[(b, '555000111')]))
        # não membro: mesma resposta de código expirado
        with self.assertRaises(servidor.ErroBotPai) as erro:
            self.t('equipe-entrar', {'bot_id': b, 'usuario': '777000111', 'codigo': codigo})
        self.assertIn('expirado', erro.exception.msg)
        r = self.t('equipe-entrar', {'bot_id': b, 'usuario': '555000111', 'codigo': codigo})
        self.assertEqual(r['permissoes'], ['sac'])
        con = servidor._con()
        try:
            hashes = [x['hash'] for x in con.execute('SELECT hash FROM filho_equipe_sessoes')]
        finally:
            con.close()
        self.assertEqual(hashes, [servidor._sha(r['equipe_sessao'])])
        # código usado não vale de novo
        self.assertEqual(self.status('equipe-entrar', {'bot_id': b, 'usuario': '555000111', 'codigo': codigo}), 400)

    def test_cinco_tentativas(self):
        b = self.bot['bot_id']
        self.t('equipe-codigo', {'bot_id': b, 'usuario': '555000111'})
        codigo = re.search(r'<code>(\d{6})</code>', self.enviados[-1][2]).group(1)
        errado = '000000' if codigo != '000000' else '111111'
        for _ in range(5):
            self.assertEqual(self.status('equipe-entrar', {'bot_id': b, 'usuario': '555000111', 'codigo': errado}), 400)
        self.assertEqual(self.status('equipe-entrar', {'bot_id': b, 'usuario': '555000111', 'codigo': codigo}), 429)

    def test_usuario_pelo_arroba_dos_clientes_do_filho(self):
        servidor.filho_sync({**self.licenca(self.bot), 'clientes': [
            {'id': '555000111', 'nome': 'Maria', 'username': 'maria_sup', 'saldo': 0, 'compras': 0, 'gasto': 0,
             'banido': False, 'ultima_compra': None}]})
        self.t('equipe-codigo', {'bot_id': self.bot['bot_id'], 'usuario': '@Maria_Sup'})
        self.assertEqual(self.enviados[-1][1], 555000111)

    def test_bot_sem_start_avisa(self):
        with patch.object(servidor, '_enviar_telegram', return_value=False):
            self.assertEqual(self.status('equipe-codigo', {'bot_id': self.bot['bot_id'], 'usuario': '555000111'}), 400)
        self.assertNotIn((self.bot['bot_id'], '555000111'), servidor._codigos_equipe)

    def test_limite_por_ip(self):
        for i in range(8):
            self.t('equipe-codigo', {'bot_id': self.bot['bot_id'], 'usuario': str(700000000 + i)})
        self.assertEqual(self.status('equipe-codigo', {'bot_id': self.bot['bot_id'], 'usuario': '700000099'}), 429)


class FilhoCanalTests(Base):
    """Menu do /admin do filho: equipe_filho.Cliente -> /api/botpai/equipe-filho (segredo da licença)."""

    def setUp(self):
        super().setUp()
        self.bot = self.criar()
        self.lic = self.licenca(self.bot)
        arq = Path(self.tmp.name) / 'licenca.json'
        arq.write_text(json.dumps({**self.lic, 'api_url': 'https://site.test'}), encoding='utf-8')
        self.arq = str(arq)
        self.posts = []

        def post(url, dados):
            self.posts.append(url)
            try:
                r = servidor.tratar('/api/botpai/equipe-filho', json.loads(json.dumps(dados)), 'ip-filho',
                                    'https://site.test')
                return SimpleNamespace(status_code=200, content=b'1', json=lambda: r)
            except servidor.ErroBotPai as e:
                corpo = {'erro': e.msg}
                return SimpleNamespace(status_code=e.status, content=b'1', json=lambda: corpo)
        p = patch.object(equipe_filho, '_post', side_effect=post)
        p.start()
        self.addCleanup(p.stop)

    def test_listar_salvar_alternar_remover_pelo_segredo(self):
        c = equipe_filho.Cliente(123456789, self.arq)
        self.assertEqual(c.listar(), [])
        m = c.salvar('555000111', 'Maria', None)
        self.assertEqual((m['id'], m['permissoes']), (555000111, []))
        self.assertEqual(c.alternar(555000111, 'sac')['permissoes'], ['sac'])
        self.assertEqual(c.alternar(555000111, 'promo')['permissoes'], ['sac', 'promo'])
        self.assertEqual(c.alternar(555000111, 'sac')['permissoes'], ['promo'])
        self.assertEqual(c.obter(555000111)['nome'], 'Maria')
        # o mesmo cadastro aparece no painel do dono (fonte única)
        self.assertEqual(self.t('equipe', {**self.dono(self.bot), 'op': 'listar'})['membros'][0]['permissoes'], ['promo'])
        self.assertTrue(c.remover(555000111))
        self.assertIsNone(c.obter(555000111))
        self.assertTrue(all(u == 'https://site.test/api/botpai/equipe-filho' for u in self.posts))
        self.assertIn(self.bot['bot_id'], c.link_painel())
        with self.assertRaises(equipe_filho.ErroEquipe):
            c.alternar(555000111, 'license')
        with self.assertRaises(equipe_filho.ErroEquipe) as erro:
            c.salvar('123456789', 'Eu', None)
        self.assertIn('dono', erro.exception.msg)

    def test_admin_do_filho_pode_e_estranho_nao(self):
        self.t('editar', {**self.dono(self.bot), 'config': {'admins': ['444444444']}})
        lic = self.licenca(self.bot)
        Path(self.arq).write_text(json.dumps({**lic, 'api_url': 'https://site.test'}), encoding='utf-8')
        self.assertEqual(equipe_filho.Cliente(444444444, self.arq).listar(), [])
        with self.assertRaises(equipe_filho.ErroEquipe) as erro:
            equipe_filho.Cliente(555000111, self.arq).listar()
        self.assertEqual(erro.exception.status, 403)
        # segredo errado
        with self.assertRaises(servidor.ErroBotPai) as e2:
            self.t('equipe-filho', {**lic, 'segredo': 'x' * 40, 'usuario_id': '123456789', 'op': 'listar'})
        self.assertEqual(e2.exception.status, 403)

    def test_sem_conexao_com_o_pai_da_mensagem_amigavel(self):
        with patch.object(equipe_filho, '_post', side_effect=OSError('rede')):
            with self.assertRaises(equipe_filho.ErroEquipe) as erro:
                equipe_filho.Cliente(123456789, self.arq).listar()
        self.assertEqual(erro.exception.msg, equipe_filho.SEM_CONEXAO)
        with self.assertRaises(equipe_filho.ErroEquipe) as erro:
            equipe_filho.Cliente(123456789, str(Path(self.tmp.name) / 'nao_existe.json')).listar()
        self.assertEqual(erro.exception.status, 503)
        with patch.object(equipe_filho, '_post', return_value=SimpleNamespace(status_code=502, content=b'',
                                                                               json=lambda: {})):
            with self.assertRaises(equipe_filho.ErroEquipe) as erro:
                equipe_filho.Cliente(123456789, self.arq).listar()
        self.assertEqual(erro.exception.msg, equipe_filho.SEM_CONEXAO)


class BotPyTests(unittest.TestCase):
    """Sem importar o bot.py (ele conecta no Telegram): confere o código-fonte."""

    @classmethod
    def setUpClass(cls):
        cls.fonte = (Path(__file__).parent / 'bot.py').read_text(encoding='utf-8')

    def test_admin_e_adm_e_botao_na_primeira_tela(self):
        self.assertIn("@bot.message_handler(commands=['admin', 'adm'])", self.fonte)
        inicio = self.fonte.index('def escolher_painel_admin(message):')
        trecho = self.fonte[inicio:self.fonte.index('def abrir_painel_telegram', inicio)]
        self.assertIn("'👥 Cadastrar Suporte / Equipe', callback_data='equipe_menu'", trecho)
        self.assertIn('Suporte / Equipe</b> — cadastre quem vai atender', trecho)

    def test_menu_da_equipe_nao_fica_mais_escondido_no_filho(self):
        inicio = self.fonte.index('def equipe_callbacks(call):')
        corpo = self.fonte[inicio:self.fonte.index('\ndef ', inicio + 10)]
        self.assertNotIn('BOTPAI_FILHO', corpo)
        self.assertNotIn('\n    def ', corpo)
        self.assertIn('equipe_filho.Cliente(ator)', self.fonte)
        self.assertNotIn("if not BOTPAI_FILHO:\n            markup.row(pbutton('Bot Pai · Alugar Bots', 'botpai_admin', 'globe'))\n"
                         "            markup.row(pbutton(", self.fonte)


if __name__ == '__main__':
    unittest.main()
