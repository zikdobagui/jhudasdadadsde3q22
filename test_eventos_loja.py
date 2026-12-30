"""Eventos da loja: Natal, Caixa Surpresa e SAC."""
import json
import os
import tempfile
from types import SimpleNamespace as N
import unittest
import unittest.mock
from unittest.mock import Mock, patch

import eventos_loja as ev


class FakeApi:
    def __init__(self):
        self.saldos = {}
        self.gifts = []
        self.compras = []
        api = self

        class InfoUser:
            @staticmethod
            def add_saldo(uid, valor):
                api.saldos[uid] = round(api.saldos.get(uid, 0) + float(valor), 2)

            @staticmethod
            def verificar_usuario(uid):
                return True

        class GiftCard:
            @staticmethod
            def create_gift(codigo, valor):
                api.gifts.append((codigo, valor))
                return True

        class MudancaHistorico:
            def add_compra(id, servico, valor, email, senha, duracao=None):
                api.compras.append((id, servico, valor))

        self.InfoUser, self.GiftCard, self.MudancaHistorico = InfoUser, GiftCard, MudancaHistorico


def usuario(uid, nome='Ana', username='ana'):
    return N(id=uid, first_name=nome, last_name='', username=username)


class EventosLojaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(ev, 'ARQ', os.path.join(self.tmp.name, 'ev.db')),
                        patch.object(ev, 'INTERVALO_ENVIO', 0),
                        patch.object(ev, 'USERS_DIR', os.path.join(self.tmp.name, 'users'))]
        for p in self.patches:
            p.start()
        ev._progresso.update(anuncio=None, envio=None)
        ev._threads.update(anuncio=None, envio=None)
        self.bot = Mock()
        self.api = FakeApi()
        self.clientes = [1, 2, 3]
        with unittest.mock.patch.dict(ev.os.environ, {'BOTPAI_FILHO': '1'}):   # começa com o evento desligado
            ev.configurar(self.bot, self.api, admins_fn=lambda: [999], clientes_fn=lambda: self.clientes)

    def tearDown(self):
        for t in ev._threads.values():
            if t is not None:
                t.join(5)
        for p in self.patches:
            p.stop()
        ev._ctx.update(bot=None, api=None, admins_fn=None, clientes_fn=None, loja_fn=None)
        self.tmp.cleanup()

    def esperar(self, chave):
        ev._threads[chave].join(5)

    def textos_para(self, uid):
        return [c.args[1] for c in self.bot.send_message.call_args_list if c.args[0] == uid]

    def ativar_natal(self):
        ev.acao('config', {'natal_ativo': True})

    # ---------------------------------------------------------------- config
    def test_config_padrao_salvar_e_sanitizar(self):
        cfg = ev.estado()['config']
        self.assertFalse(cfg['natal_ativo'])
        self.assertTrue(cfg['natal_botao_menu'])
        self.assertFalse(ev.mostrar_botao_natal())
        r = ev.acao('config', {'natal_ativo': 'true', 'sac_ativo': False,
                               'natal_texto': '<b>Oi</b> <script>x</script> <a href="https://x.com">l</a>'})
        self.assertTrue(r['config']['natal_ativo'])
        self.assertFalse(r['config']['sac_ativo'])
        self.assertEqual(r['config']['natal_texto'],
                         '<b>Oi</b> &lt;script&gt;x&lt;/script&gt; <a href="https://x.com">l</a>')
        self.assertTrue(ev.mostrar_botao_natal())
        self.assertFalse(ev.sac_ativo())
        json.dumps(ev.estado())

    def test_config_validacoes(self):
        with self.assertRaises(ev.ErroEvento):
            ev.acao('config', {'caixa_texto': 'x' * 1501})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('config', {'caixa_texto': '<b>sem fechar'})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('config', {'natal_texto': '   '})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('nao_existe', {})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('config', ['x'])

    # ---------------------------------------------------------------- natal
    def test_pedido_cria_edita_e_avisa_admin(self):
        with self.assertRaises(ev.ErroEvento):
            ev.registrar_pedido(usuario(1), 'um PS5')  # evento desligado
        self.ativar_natal()
        pid, editado = ev.registrar_pedido(usuario(1, '<b>Ana</b>'), 'um PS5')
        self.assertFalse(editado)
        pid2, editado = ev.registrar_pedido(usuario(1), 'uma Netflix <i>')
        self.assertEqual((pid2, editado), (pid, True))
        with self.assertRaises(ev.ErroEvento):
            ev.registrar_pedido(usuario(1), 'x' * 301)
        st = ev.estado()['natal']
        self.assertEqual(len(st['pedidos']), 1)
        self.assertEqual(st['pedidos'][0]['desejo'], 'uma Netflix <i>')
        self.assertEqual(st['contagem'], {'pendente': 1, 'aprovado': 0, 'recusado': 0})
        avisos = self.textos_para(999)
        self.assertEqual(len(avisos), 2)
        self.assertIn('&lt;i&gt;', avisos[1])
        self.assertNotIn('<b>Ana</b>', avisos[0])

    def aprovar(self, uid, premio, mensagem='Feliz Natal!'):
        self.ativar_natal()
        pid, _ = ev.registrar_pedido(usuario(uid), 'presente')
        self.bot.send_message.reset_mock()
        r = ev.acao('natal_responder', {'id': pid, 'decisao': 'aprovar', 'mensagem': mensagem, 'premio': premio})
        self.assertTrue(r['ok'])
        return pid, r, self.textos_para(uid)[-1]

    def test_aprovar_com_saldo(self):
        pid, r, msg = self.aprovar(1, {'tipo': 'saldo', 'valor': 10})
        self.assertEqual(self.api.saldos[1], 10)
        self.assertIn('R$ 10,00', msg)
        self.assertIn('Feliz Natal!', msg)
        pedido = ev.estado()['natal']['pedidos'][0]
        self.assertEqual(pedido['status'], 'aprovado')
        self.assertEqual(pedido['premio'], r['entregue'])
        with self.assertRaises(ev.ErroEvento) as ctx:
            ev.acao('natal_responder', {'id': pid, 'decisao': 'aprovar', 'premio': {'tipo': 'saldo', 'valor': 10}})
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.api.saldos[1], 10)

    def test_aprovar_com_gift(self):
        _, _, msg = self.aprovar(1, {'tipo': 'gift', 'valor': 25})
        codigo, valor = self.api.gifts[0]
        self.assertEqual((len(codigo), valor), (10, 25.0))
        self.assertIn(codigo, msg)

    def test_aprovar_com_cupom_escapa_texto(self):
        _, r, msg = self.aprovar(1, {'tipo': 'cupom', 'texto': 'NATAL10 <b>'})
        self.assertIn('NATAL10 &lt;b&gt;', msg)

    def test_aprovar_com_produto(self):
        _, r, msg = self.aprovar(1, {'tipo': 'produto', 'titulo': 'Netflix', 'texto': 'login:senha'})
        self.assertIn('login:senha', msg)
        self.assertNotIn('login:senha', r['entregue'])

    def test_aprovar_com_desconto_vira_cashback(self):
        self.aprovar(1, {'tipo': 'desconto', 'valor': 10, 'valor_max': 5})
        self.assertNotIn(1, self.api.saldos)
        self.api.MudancaHistorico.add_compra(1, 'Netflix', 100, 'e', 's', 30)  # 10% de 100 = 10, teto 5
        self.assertEqual(self.api.compras, [(1, 'Netflix', 100)])
        self.assertEqual(self.api.saldos[1], 5)
        self.assertIn('Desconto aplicado', self.textos_para(1)[-1])
        self.api.MudancaHistorico.add_compra(1, 'Netflix', 100, 'e', 's', duracao=30)
        self.assertEqual(self.api.saldos[1], 5)  # desconto só vale uma vez

    def test_recusar_e_validacoes(self):
        self.ativar_natal()
        pid, _ = ev.registrar_pedido(usuario(2), 'carro')
        with self.assertRaises(ev.ErroEvento):
            ev.acao('natal_responder', {'id': pid, 'decisao': 'talvez'})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('natal_responder', {'id': pid, 'decisao': 'aprovar', 'premio': {'tipo': 'saldo', 'valor': 5000}})
        with self.assertRaises(ev.ErroEvento) as ctx:
            ev.acao('natal_responder', {'id': 9999, 'decisao': 'recusar'})
        self.assertEqual(ctx.exception.status, 404)
        r = ev.acao('natal_responder', {'id': pid, 'decisao': 'recusar', 'mensagem': 'Fica pra próxima'})
        self.assertEqual(r, {'ok': True, 'entregue': None})
        self.assertIn('Fica pra próxima', self.textos_para(2)[-1])
        self.assertEqual(ev.estado()['natal']['contagem']['recusado'], 1)
        self.assertEqual(ev.acao('natal_remover', {'id': pid}), {'ok': True})
        self.assertEqual(ev.estado()['natal']['pedidos'], [])

    def test_anuncio_em_segundo_plano_pula_falhas(self):
        with self.assertRaises(ev.ErroEvento):
            ev.acao('natal_anunciar', {})
        self.ativar_natal()
        self.bot.send_message.side_effect = lambda uid, *a, **k: (_ for _ in ()).throw(Exception('blocked')) if uid == 2 else None
        r = ev.acao('natal_anunciar', {'texto': '<b>Natal!</b>'})
        self.assertEqual(r, {'total': 3})
        self.esperar('anuncio')
        an = ev.estado()['natal']['anuncio']
        self.assertEqual((an['rodando'], an['total'], an['ok'], an['falha']), (False, 3, 2, 1))
        kwargs = self.bot.send_message.call_args_list[0].kwargs
        self.assertEqual(kwargs['reply_markup'].keyboard[0][0].callback_data, 'ev_natal_pedir')

    # ---------------------------------------------------------------- caixa
    def test_premio_validacoes(self):
        for dados in ({'tipo': 'x'}, {'tipo': 'saldo', 'valor': 0}, {'tipo': 'desconto', 'valor': 95},
                      {'tipo': 'produto', 'titulo': 'X'}, {'tipo': 'produto', 'texto': 'a'},
                      {'tipo': 'cupom'}, {'tipo': 'saldo', 'valor': 1, 'peso': 0},
                      {'tipo': 'saldo', 'valor': 1, 'titulo': 'x' * 61}, {'tipo': 'saldo', 'valor': 1, 'estoque': -1}):
            with self.assertRaises(ev.ErroEvento, msg=dados):
                ev.acao('premio_salvar', dados)
        p = ev.acao('premio_salvar', {'tipo': 'desconto', 'valor': 15})['premio']
        self.assertEqual((p['valor_max'], p['peso'], p['estoque'], p['ativo'], p['titulo']), (50.0, 10, None, True, '15% de desconto'))
        self.assertEqual(ev.acao('premio_remover', {'id': p['id']}), {'ok': True})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('premio_remover', {'id': p['id']})

    def test_produto_consome_linhas_e_nao_vaza(self):
        p = ev.acao('premio_salvar', {'tipo': 'produto', 'titulo': 'Netflix', 'texto': 'aaa:1\n\nbbb:2\n'})['premio']
        self.assertEqual(p['estoque'], 2)
        self.assertNotIn('aaa:1', json.dumps(ev.estado()))
        # editar sem texto mantém as linhas; com texto substitui
        p = ev.acao('premio_salvar', {'id': p['id'], 'tipo': 'produto', 'titulo': 'Netflix 4K'})['premio']
        self.assertEqual(p['estoque'], 2)
        ev.acao('caixa_enviar', {'alvo': 'todos'})
        self.esperar('envio')
        tokens = self.tokens()
        entregues = []
        for uid in (1, 2, 3):
            ok, texto = ev.abrir_caixa(uid, tokens[uid])
            entregues.append((ok, texto))
        self.assertTrue(entregues[0][0] and entregues[1][0])
        self.assertIn('aaa:1', entregues[0][1])
        self.assertIn('bbb:2', entregues[1][1])
        self.assertFalse(entregues[2][0])  # acabou o estoque: a caixa continua fechada
        st = ev.estado()['caixa']
        self.assertEqual((st['premios'][0]['estoque'], st['premios'][0]['entregues'], st['abertas']), (0, 2, 2))
        p = ev.acao('premio_salvar', {'id': p['id'], 'tipo': 'produto', 'titulo': 'Netflix', 'texto': 'ccc:3'})['premio']
        self.assertEqual(p['estoque'], 1)
        ok, texto = ev.abrir_caixa(3, tokens[3])
        self.assertTrue(ok)
        self.assertIn('ccc:3', texto)

    def tokens(self):
        saida = {}
        for c in self.bot.send_message.call_args_list:
            mk = c.kwargs.get('reply_markup')
            if mk is not None and mk.keyboard[0][0].callback_data.startswith('ev_caixa:'):
                saida[c.args[0]] = mk.keyboard[0][0].callback_data.split(':', 1)[1]
        return saida

    def test_caixa_abre_uma_vez_e_so_pelo_dono(self):
        with self.assertRaises(ev.ErroEvento):
            ev.acao('caixa_enviar', {'alvo': 'todos'})  # sem prêmios
        ev.acao('premio_salvar', {'tipo': 'saldo', 'valor': 2, 'estoque': 5})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('caixa_enviar', {'alvo': 'cliente'})
        self.assertEqual(ev.acao('caixa_enviar', {'alvo': 'cliente', 'user_id': 1}), {'total': 1})
        self.esperar('envio')
        token = self.tokens()[1]
        self.assertLessEqual(len(('ev_caixa:' + token).encode()), 64)
        self.assertEqual(ev.abrir_caixa(2, token)[0], False)
        ok, texto = ev.abrir_caixa(1, token)
        self.assertTrue(ok)
        self.assertIn('R$ 2,00', texto)
        self.assertEqual(ev.abrir_caixa(1, token), (False, 'Esta caixa já foi aberta.'))
        self.assertEqual(self.api.saldos[1], 2)
        st = ev.estado()['caixa']
        self.assertEqual((st['enviadas'], st['abertas'], st['premios'][0]['estoque']), (1, 1, 4))
        self.assertEqual(st['ultimas'][0]['status'], 'aberta')

    def test_envio_aleatorio_e_falhas_removem_caixa(self):
        ev.acao('premio_salvar', {'tipo': 'cupom', 'texto': 'X'})
        self.bot.send_message.side_effect = lambda uid, *a, **k: (_ for _ in ()).throw(Exception('x')) if uid == 3 else None
        self.clientes = [1, 2, 3, 4, 5]
        with self.assertRaises(ev.ErroEvento):
            ev.acao('caixa_enviar', {'alvo': 'aleatorio', 'quantidade': 0})
        self.assertEqual(ev.acao('caixa_enviar', {'alvo': 'todos'}), {'total': 5})
        self.esperar('envio')
        st = ev.estado()['caixa']
        self.assertEqual((st['envio']['ok'], st['envio']['falha'], st['enviadas']), (4, 1, 4))
        self.assertEqual(ev.acao('caixa_enviar', {'alvo': 'aleatorio', 'quantidade': 2}), {'total': 2})

    def test_envio_em_andamento_da_409(self):
        ev.acao('premio_salvar', {'tipo': 'cupom', 'texto': 'X'})
        ev._progresso['envio'] = {'rodando': True, 'total': 1, 'ok': 0, 'falha': 0, 'em': 0}
        with self.assertRaises(ev.ErroEvento) as ctx:
            ev.acao('caixa_enviar', {'alvo': 'todos'})
        self.assertEqual(ctx.exception.status, 409)

    def test_sorteio_respeita_peso_e_estoque(self):
        a = ev.acao('premio_salvar', {'tipo': 'cupom', 'texto': 'A', 'peso': 1000})['premio']
        b = ev.acao('premio_salvar', {'tipo': 'cupom', 'texto': 'B', 'peso': 1})['premio']
        ev.acao('premio_salvar', {'tipo': 'cupom', 'texto': 'C', 'peso': 1000, 'ativo': False})
        ev.acao('premio_salvar', {'tipo': 'cupom', 'texto': 'D', 'peso': 1000, 'estoque': 0})
        chances = {p['id']: p['chance_pct'] for p in ev.estado()['caixa']['premios']}
        self.assertEqual(chances[a['id']], 99.9)
        self.assertEqual(sorted(chances.values())[:2], [0.0, 0.0])
        with patch.object(ev._rng, 'randrange', return_value=1000):
            c = ev._con()
            self.assertEqual(ev._sortear(c)['id'], b['id'])
            c.close()
        with patch.object(ev._rng, 'randrange', return_value=0):
            c = ev._con()
            self.assertEqual(ev._sortear(c)['id'], a['id'])
            c.close()

    def test_desconto_da_caixa_aplicado_na_proxima_compra(self):
        ev.acao('premio_salvar', {'tipo': 'desconto', 'valor': 20})
        ev.acao('caixa_enviar', {'alvo': 'cliente', 'user_id': 2})
        self.esperar('envio')
        self.assertTrue(ev.abrir_caixa(2, self.tokens()[2])[0])
        self.api.MudancaHistorico.add_compra(1, 'X', 50, 'e', 's')  # outro cliente: nada
        self.assertNotIn(1, self.api.saldos)
        self.api.MudancaHistorico.add_compra(2, 'X', 50, 'e', 's')
        self.assertEqual(self.api.saldos[2], 10)

    def test_add_compra_nao_quebra_e_nao_envolve_duas_vezes(self):
        ev.configurar(self.bot, self.api, admins_fn=lambda: [999], clientes_fn=lambda: self.clientes)
        fn = self.api.MudancaHistorico.add_compra
        self.assertFalse(hasattr(fn._original, '_eventos_loja'))
        with patch.object(ev, 'aplicar_desconto', side_effect=RuntimeError('boom')):
            self.api.MudancaHistorico.add_compra(1, 'X', 10, 'e', 's')
        self.assertEqual(len(self.api.compras), 1)

    # ---------------------------------------------------------------- SAC
    def test_sac_protocolo_limite_resposta_e_status(self):
        prot = ev.registrar_sac(usuario(5), 'sugestao', 'Mais <b>produtos</b>')
        self.assertEqual(prot, '#000001')
        self.assertIn('Mais &lt;b&gt;produtos', self.textos_para(999)[-1])
        with self.assertRaises(ev.ErroEvento):
            ev.registrar_sac(usuario(5), 'outro', 'x')
        with self.assertRaises(ev.ErroEvento):
            ev.registrar_sac(usuario(5), 'reclamacao', 'x' * 1001)
        for _ in range(4):
            ev.registrar_sac(usuario(5), 'reclamacao', 'demorou')
        with self.assertRaises(ev.ErroEvento) as ctx:
            ev.registrar_sac(usuario(5), 'reclamacao', 'de novo')
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(ev.sac_restante(5), 0)
        ev.registrar_sac(usuario(6), 'sugestao', 'oi')  # outro cliente não é afetado
        with self.assertRaises(ev.ErroEvento):
            ev.acao('sac_responder', {'id': 1, 'mensagem': ''})
        self.assertEqual(ev.acao('sac_responder', {'id': 1, 'mensagem': 'Obrigado!'}), {'ok': True})
        self.assertIn('Obrigado!', self.textos_para(5)[-1])
        self.assertIn('#000001', self.textos_para(5)[-1])
        self.assertEqual(ev.acao('sac_status', {'id': 2, 'status': 'arquivado'}), {'ok': True})
        with self.assertRaises(ev.ErroEvento):
            ev.acao('sac_status', {'id': 2, 'status': 'respondido'})
        st = ev.estado()['sac']
        self.assertEqual(st['contagem'], {'aberto': 4, 'respondido': 1, 'arquivado': 1})
        item = next(i for i in st['itens'] if i['id'] == 1)
        self.assertEqual((item['status'], item['resposta'], item['tipo']), ('respondido', 'Obrigado!', 'sugestao'))

    def test_sac_resposta_falha_no_envio(self):
        ev.registrar_sac(usuario(5), 'sugestao', 'oi')
        self.bot.send_message.side_effect = Exception('blocked')
        with self.assertRaises(ev.ErroEvento) as ctx:
            ev.acao('sac_responder', {'id': 1, 'mensagem': 'Oi'})
        self.assertEqual(ctx.exception.status, 502)
        self.assertEqual(ev.estado()['sac']['itens'][0]['status'], 'aberto')

    def test_sac_desligado(self):
        ev.acao('config', {'sac_ativo': False})
        with self.assertRaises(ev.ErroEvento):
            ev.registrar_sac(usuario(5), 'sugestao', 'oi')

    # ---------------------------------------------------------------- telegram
    def callback(self, data, uid=1):
        return N(id='cb', data=data, from_user=usuario(uid),
                 message=N(chat=N(id=uid, type='private'), message_id=77))

    def test_handlers_caixa_e_sac(self):
        bot = Mock()
        h = ev.instalar_handlers(bot, pode_usar=lambda uid, chat: uid != 9)
        self.assertEqual(bot.callback_query_handler.call_count, 1)
        bot.message_handler.assert_called_once_with(commands=['sac'])
        ev.acao('premio_salvar', {'tipo': 'saldo', 'valor': 3})
        ev.acao('caixa_enviar', {'alvo': 'cliente', 'user_id': 1})
        self.esperar('envio')
        token = self.tokens()[1]
        with patch.object(ev.time, 'sleep'):
            h['callback'](self.callback('ev_caixa:' + token))
        textos = [c.args[0] for c in bot.edit_message_text.call_args_list]
        self.assertEqual(textos[0], '🎆 Abrindo sua caixa... ✨')
        self.assertIn('R$ 3,00', textos[1])
        h['callback'](self.callback('ev_caixa:' + token))
        self.assertTrue(bot.answer_callback_query.call_args.kwargs['show_alert'])
        self.assertEqual(self.api.saldos[1], 3)
        # bloqueado pelo pode_usar
        bot.reset_mock()
        h['callback'](self.callback('ev_sac', uid=9))
        bot.send_message.assert_not_called()
        # fluxo do SAC com texto
        h['callback'](self.callback('ev_sac:reclamacao', uid=4))
        bot.register_next_step_handler.assert_called_once()
        msg = N(text='Produto veio errado', chat=N(id=4, type='private'), from_user=usuario(4))
        h['receber_sac'](msg, 'reclamacao')
        self.assertIn('#000001', bot.send_message.call_args.args[1])
        # comando digitado no lugar do texto é repassado, não vira pedido
        cmd = N(text='/start', chat=N(id=4, type='private'), from_user=usuario(4))
        h['receber_sac'](cmd, 'reclamacao')
        bot.process_new_messages.assert_called_once_with([cmd])
        self.assertEqual(ev.estado()['sac']['contagem']['aberto'], 1)

    def test_menu_sac_suporte_direto_ticket_e_tempos(self):
        link = Mock(return_value='https://t.me/suporte')
        self.api.CredentialsChange = N(SuporteInfo=N(link_suporte=link))
        ev.acao('config', {'sac_tempo_direto': ' até 10  minutos ', 'sac_tempo_ticket': 'até <24h'})
        bot = Mock()
        h = ev.instalar_handlers(bot)

        def menu():
            h['callback'](self.callback('ev_sac', uid=4))
            args = bot.send_message.call_args
            return args.args[1], [b for linha in args.kwargs['reply_markup'].keyboard for b in linha]

        texto, botoes = menu()
        self.assertIn('Tempo de resposta: <b>até 10 minutos</b>', texto)
        self.assertIn('Tempo de resposta: <b>até &lt;24h</b>', texto)
        self.assertEqual((botoes[0].url, botoes[0].callback_data), ('https://t.me/suporte', None))
        self.assertEqual([b.callback_data for b in botoes[1:]],
                         ['ev_sac:ticket', 'ev_sac:sugestao', 'ev_sac:reclamacao', 'ev_cancelar'])
        # sem link válido some só o suporte direto; tempo vazio não aparece
        ev.acao('config', {'sac_tempo_ticket': ''})
        for ruim in ('', 'None', 'suporte'):
            link.return_value = ruim
            texto, botoes = menu()
            self.assertNotIn('Suporte direto', texto)
            self.assertNotIn('Tempo de resposta', texto)
            self.assertEqual(botoes[0].callback_data, 'ev_sac:ticket')
        link.return_value = 't.me/x'
        self.assertEqual(ev.link_suporte_direto(), 'https://t.me/x')
        with self.assertRaises(ev.ErroEvento):
            ev.acao('config', {'sac_tempo_direto': 'x' * 61})
        # ticket completo
        h['callback'](self.callback('ev_sac:ticket', uid=4))
        h['receber_sac'](N(text='Tem garantia?', chat=N(id=4, type='private'), from_user=usuario(4)), 'ticket')
        self.assertIn('Recebemos sua mensagem', bot.send_message.call_args.args[1])
        self.assertEqual(ev.estado()['sac']['itens'][0]['tipo'], 'ticket')
        self.assertIn('Ticket', self.textos_para(999)[-1])

    def test_virada_para_ano_novo(self):
        from unittest.mock import patch
        with ev._lock:   # bot que vinha com o Natal no ar, texto próprio e um pedido pendente
            c = ev._con()
            c.execute("DELETE FROM config")
            ev._kv_set(c, 'config', {'natal_ativo': False, 'natal_texto': 'Texto do Natal', 'sac_ativo': False})
            c.execute("INSERT INTO pedidos (user_id, nome, desejo, status, criado_em) VALUES (77, 'Ana', 'Bola', 'pendente', 100)")
            c.commit()
            c.close()
        with patch.dict(ev.os.environ, {'BOTPAI_FILHO': '0'}):
            ev._virar_ano_novo()
        cfg = ev.config()
        self.assertTrue(cfg['natal_ativo'])
        self.assertFalse(cfg['sac_ativo'])
        self.assertIn('Ano-Novo', cfg['natal_texto'])
        # o pedido de Natal não é sobrescrito pelo de Ano-Novo e é respondido como Natal
        self.assertIsNone(ev.pedido_pendente(77))
        antigo = next(p for p in ev.estado()['natal']['pedidos'] if p['user_id'] == 77)
        self.assertEqual(antigo['desejo'], 'Bola')
        with patch.object(ev, '_tentar_enviar') as envia:
            ev.acao('natal_responder', {'id': antigo['id'], 'decisao': 'aprovar'})
        self.assertIn('pedido de Natal foi aprovado', envia.call_args[0][1])
        # roda uma vez só: desligar pelo painel continua valendo depois de reiniciar
        ev.acao('config', {'natal_ativo': False})
        ev._virar_ano_novo()
        self.assertFalse(ev.config()['natal_ativo'])

    def test_virada_nao_liga_evento_no_bot_filho(self):
        from unittest.mock import patch
        with ev._lock:
            c = ev._con()
            c.execute("DELETE FROM config")
            c.commit()
            c.close()
        with patch.dict(ev.os.environ, {'BOTPAI_FILHO': '1'}):
            ev._virar_ano_novo()
        self.assertFalse(ev.config()['natal_ativo'])
        self.assertIn('Ano-Novo', ev.config()['natal_texto'])

    def test_handler_pedido_natal(self):
        bot = Mock()
        h = ev.instalar_handlers(bot)
        h['callback'](self.callback('ev_natal_pedir'))
        self.assertIn('não está ativo', bot.send_message.call_args.args[1])
        self.ativar_natal()
        h['callback'](self.callback('ev_natal_pedir'))
        bot.register_next_step_handler.assert_called_once()
        h['receber_desejo'](N(text='Um PS5', chat=N(id=1, type='private'), from_user=usuario(1)))
        self.assertEqual(ev.pedido_pendente(1)['desejo'], 'Um PS5')
        h['callback'](self.callback('ev_cancelar'))
        bot.clear_step_handler_by_chat_id.assert_called_once_with(1)


if __name__ == '__main__':
    unittest.main()
