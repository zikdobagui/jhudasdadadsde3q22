"""Bot Pai: comando 'evento' (Natal, caixa surpresa e SAC dos filhos), retrato `eventos` e o worker do filho."""
import json
import sys
import time
import types
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import botpai_servidor as servidor
import botpai_filho_sync as filho_sync
from test_botpai_clientes import Base


def _estado(**extra):
    base = {'config': {'natal_ativo': True, 'natal_texto': 'Feliz Natal', 'natal_botao_menu': True,
                       'caixa_texto': '', 'sac_ativo': True},
            'natal': {'pedidos': [], 'contagem': {'pendente': 0, 'aprovado': 0, 'recusado': 0},
                      'anuncio': {'rodando': False, 'total': 0, 'ok': 0, 'falha': 0, 'em': None}},
            'caixa': {'premios': [], 'enviadas': 0, 'abertas': 0, 'ultimas': [],
                      'envio': {'rodando': False, 'total': 0, 'ok': 0, 'falha': 0, 'em': None}},
            'sac': {'itens': [], 'contagem': {'aberto': 0, 'respondido': 0, 'arquivado': 0}}}
    base.update(extra)
    return base


class ServidorEventosTests(Base):
    def evento(self, bot, acao, dados=None, **extra):
        return servidor.comando({**self.auth(bot), 'tipo': 'evento', 'acao': acao, 'dados': dados, **extra}, 'ip')

    def erro(self, bot, acao, dados=None):
        with self.assertRaises(servidor.ErroBotPai) as e:
            self.evento(bot, acao, dados)
        return e.exception

    def test_validacao_e_resumo(self):
        bot = self.criar()
        self.assertEqual(self.erro(bot, 'apagar_tudo').msg, 'Ação de evento inválida.')
        self.erro(bot, 'config', ['x'])
        self.erro(bot, 'config', 'texto')
        self.assertEqual(self.erro(bot, 'premio_salvar', {'tipo': 'produto', 'texto': 'x' * 120_001}).status, 413)
        self.erro(bot, 'natal_remover', {})
        self.erro(bot, 'natal_remover', {'id': {'a': 1}})
        self.erro(bot, 'natal_responder', {'id': 1, 'decisao': 'talvez'})
        self.erro(bot, 'sac_status', {'id': 1, 'status': 'respondido'})
        self.erro(bot, 'sac_responder', {'id': 1, 'mensagem': '  '})
        self.erro(bot, 'sac_responder', {'id': 1, 'mensagem': 'x' * 2001})
        self.erro(bot, 'caixa_enviar', {'alvo': 'grupo'})
        self.erro(bot, 'caixa_enviar', {'alvo': 'cliente', 'user_id': 'abc'})
        for qtd in (0, 5001, 'x', None):
            self.erro(bot, 'caixa_enviar', {'alvo': 'aleatorio', 'quantidade': qtd})
        casos = [
            ('config', {'natal_ativo': True, 'sac_ativo': False}, 'Eventos: Ano-Novo ligado, SAC desligado'),
            ('config', None, 'Eventos: configurações'),
            ('natal_responder', {'id': 7, 'decisao': 'aprovar', 'premio': {'tipo': 'saldo', 'valor': 10}},
             'Ano-Novo: aprovar pedido #7 com saldo R$ 10,00'),
            ('natal_responder', {'id': 8, 'decisao': 'recusar'}, 'Ano-Novo: recusar pedido #8'),
            ('natal_remover', {'id': 9}, 'Ano-Novo: remover pedido #9'),
            ('premio_salvar', {'tipo': 'desconto', 'valor': 15}, 'Caixa surpresa: novo prêmio (desconto de 15%)'),
            ('premio_salvar', {'id': 3, 'tipo': 'produto', 'titulo': 'Netflix', 'texto': 'a\nb'},
             'Caixa surpresa: editar prêmio #3 (produto "Netflix")'),
            ('premio_remover', {'id': 3}, 'Caixa surpresa: remover prêmio #3'),
            ('caixa_enviar', {'alvo': 'cliente', 'user_id': '123456'}, 'Caixa surpresa para 123456'),
            ('sac_responder', {'id': 4, 'mensagem': 'Obrigado!'}, 'SAC: responder #4'),
            ('sac_status', {'id': 4, 'status': 'arquivado'}, 'SAC: arquivar #4'),
            ('sac_status', {'id': 4, 'status': 'aberto'}, 'SAC: reabrir #4'),
        ]
        for acao, dados, resumo in casos:
            self.assertEqual(self.evento(bot, acao, dados)['comando']['resumo'], resumo)
            servidor._tentativas.clear()
        entregues = servidor.filho_sync(self.filho(bot))['comandos']
        self.assertEqual(entregues[0], {'id': entregues[0]['id'], 'tipo': 'evento',
                                        'dados': {'acao': 'config', 'dados': {'natal_ativo': True, 'sac_ativo': False}}})
        self.assertEqual(entregues[1]['dados'], {'acao': 'config', 'dados': {}})
        caixa = next(c for c in entregues if c['dados']['acao'] == 'caixa_enviar')
        self.assertEqual(caixa['dados']['dados']['user_id'], 123456)
        # Prêmio "produto" grande (uma linha por unidade) cabe.
        linhas = '\n'.join(f'login{i}:senha{i}' for i in range(5000))
        self.assertLess(len(linhas), servidor.EVENTO_DADOS_MAX)
        self.evento(bot, 'premio_salvar', {'tipo': 'produto', 'titulo': 'Contas', 'texto': linhas})

    def test_um_envio_por_vez_e_limite_proprio(self):
        bot = self.criar()
        lic = self.filho(bot)
        self.evento(bot, 'natal_anunciar', {'texto': 'Ho ho ho'})
        self.assertEqual(self.erro(bot, 'natal_anunciar').status, 409)
        caixa = self.evento(bot, 'caixa_enviar', {'alvo': 'todos'})['comando']
        self.assertEqual(caixa['resumo'], 'Caixa surpresa para todos os clientes')
        self.assertEqual(self.erro(bot, 'caixa_enviar', {'alvo': 'cliente', 'user_id': '123456'}).status, 409)
        # Não conta no limite das mensagens para todos, nem o contrário.
        servidor.comando({**self.auth(bot), 'tipo': 'mensagem', 'alvo': 'todos', 'texto': 'oi'}, 'ip')
        feitos = 2
        while feitos < servidor.EVENTOS_ENVIOS_DIA:
            resp = servidor.filho_sync({**lic, 'resultados': [
                {'id': c['id'], 'status': 'feito', 'resultado': {'ok': True}}
                for c in servidor.eventos(self.auth(bot), 'ip')['comandos']]})
            self.assertIsNotNone(resp)
            self.evento(bot, 'caixa_enviar', {'alvo': 'aleatorio', 'quantidade': 3})
            servidor._tentativas.clear()
            feitos += 1
        servidor.filho_sync({**lic, 'resultados': [
            {'id': c['id'], 'status': 'feito', 'resultado': {}} for c in servidor.eventos(self.auth(bot), 'ip')['comandos']]})
        self.assertEqual(self.erro(bot, 'natal_anunciar').status, 429)
        # Caixa para um cliente e ações comuns continuam livres.
        self.evento(bot, 'caixa_enviar', {'alvo': 'cliente', 'user_id': '123456'})
        self.evento(bot, 'config', {'natal_ativo': False})

    def test_retrato_eventos_guardado_com_limite_e_rota_autenticada(self):
        bot = self.criar()
        lic = self.filho(bot)
        vazio = servidor.tratar('/api/botpai/eventos', self.auth(bot), 'ip', '')
        self.assertEqual((vazio['eventos'], vazio['atualizado_em'], vazio['online'], vazio['comandos']),
                         (None, None, False, []))
        estado = _estado()
        servidor.filho_sync({**lic, 'eventos': estado})
        dados = servidor.eventos(self.auth(bot), 'ip')
        self.assertEqual(dados['eventos'], estado)
        self.assertAlmostEqual(dados['atualizado_em'], time.time(), delta=5)
        # Sem `eventos` no sync, ou lixo / grande demais: mantém o último retrato.
        servidor.filho_sync({**lic, 'eventos': 'lixo'})
        servidor.filho_sync({**lic, 'eventos': {'x': 'y' * (servidor.EVENTOS_SNAPSHOT_MAX + 1)}})
        servidor.filho_sync({**lic, 'eventos': {'x': float('nan')}})
        servidor.filho_sync(lic)
        self.assertEqual(servidor.eventos(self.auth(bot), 'ip')['eventos'], estado)
        novo = _estado(sac={'itens': [{'id': 1, 'texto': '<b>oi</b>'}], 'contagem': {'aberto': 1}})
        servidor.filho_sync({**lic, 'eventos': novo})
        self.assertEqual(servidor.eventos(self.auth(bot), 'ip')['eventos']['sac']['contagem'], {'aberto': 1})
        # Outro bot não vê este retrato.
        outro = self.criar(owner=987654321, token_id=333333333)
        self.assertIsNone(servidor.eventos(self.auth(outro), 'ip')['eventos'])
        # Mesma autenticação do painel: chave errada falha; sessão do dono verificado passa.
        with self.assertRaises(servidor.ErroBotPai) as e:
            servidor.tratar('/api/botpai/eventos', {'bot_id': bot['bot_id'], 'chave': 'errada'}, 'ip', '')
        self.assertEqual(e.exception.status, 401)
        self.assertEqual(servidor.tratar('/api/botpai/eventos', {'bot_id': bot['bot_id']}, 'ip', '', 123456789)
                         ['eventos']['sac']['contagem'], {'aberto': 1})
        with self.assertRaises(servidor.ErroBotPai):
            servidor.tratar('/api/botpai/eventos', {'bot_id': bot['bot_id']}, 'ip', '', 555555)

    def test_rota_eventos_lista_comandos_com_resultado(self):
        bot = self.criar()
        lic = self.filho(bot)
        servidor.comando({**self.auth(bot), 'tipo': 'banir', 'user_id': '123456'}, 'ip')
        cid = self.evento(bot, 'sac_responder', {'id': 5, 'mensagem': 'Resolvido'})['comando']['id']
        self.assertEqual(servidor.filho_sync(lic)['comandos'][-1]['id'], cid)
        servidor.filho_sync({**lic, 'resultados': [{'id': cid, 'status': 'erro',
                                                    'resultado': {'erro': 'Item não encontrado.'}}]})
        cmds = servidor.eventos(self.auth(bot), 'ip')['comandos']
        self.assertEqual([c['id'] for c in cmds], [cid])
        self.assertEqual((cmds[0]['status'], cmds[0]['resultado']), ('erro', {'erro': 'Item não encontrado.'}))

    def test_webapp_aceita_comando_maior(self):
        import webapp
        from io import BytesIO
        h = object.__new__(webapp._H)
        h.client_address = ('127.0.0.1', 0)
        h._resp = Mock()
        corpo = json.dumps({'bot_id': 'BF-1', 'tipo': 'evento', 'acao': 'premio_salvar',
                            'dados': {'tipo': 'produto', 'texto': 'x' * 100_000}}).encode()
        h.headers, h.path, h.rfile = {'Content-Length': str(len(corpo))}, '/api/botpai/comando', BytesIO(corpo)
        with patch('whatsapp_api.handle', return_value=False), \
                patch.object(servidor, 'tratar', return_value={'ok': True}) as tratar:
            h.do_POST()
        self.assertEqual(tratar.call_args.args[1]['acao'], 'premio_salvar')
        self.assertEqual(h._resp.call_args.args[0], 200)


class _ErroEvento(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


class WorkerEventosTests(unittest.TestCase):
    def setUp(self):
        self.fake = types.ModuleType('eventos_loja')
        self.fake.ErroEvento = _ErroEvento
        self.estado = _estado()
        self.fake.estado = Mock(side_effect=lambda limite=200: json.loads(json.dumps(self.estado)))
        self.fake.acao = Mock(return_value={'total': 12, 'config': {'natal_ativo': True}})
        p = patch.dict(sys.modules, {'eventos_loja': self.fake})
        p.start()
        self.addCleanup(p.stop)
        self.post = Mock()
        self.sinc = filho_sync.Sincronizador(
            Mock(), {'api_url': 'https://site.test', 'bot_id': 'BF-1', 'segredo': 's' * 40, 'runner_id': 'r' * 20},
            database=SimpleNamespace(), api=SimpleNamespace(), post=self.post, pasta_usuarios='/nao/existe',
            dormir=lambda s: None)

    def resposta(self, comandos=()):
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'intervalo': 15, 'comandos': list(comandos)})

    def corpo(self):
        return self.post.call_args.kwargs['json']

    def test_executa_evento_e_manda_retrato_logo_depois(self):
        self.post.return_value = self.resposta([
            {'id': 1, 'tipo': 'evento', 'dados': {'acao': 'natal_anunciar', 'dados': {'texto': 'Oi'}}}])
        self.assertEqual(self.sinc.ciclo(), 1)  # o retrato novo sobe já no próximo ciclo
        eventos = dict(self.corpo()['eventos'])  # primeiro ciclo sempre manda
        self.assertIn('cupons', eventos)       # cupons e promoções do filho sobem junto
        self.assertIn('promocoes', eventos)
        eventos.pop('cupons'); eventos.pop('promocoes')
        self.assertEqual(eventos, self.estado)
        self.fake.acao.assert_called_once_with('natal_anunciar', {'texto': 'Oi'}, autor='painel')
        self.assertEqual(self.sinc.resultados, [{'id': 1, 'status': 'feito', 'resultado': {'ok': True, 'total': 12}}])
        self.post.return_value = self.resposta()
        self.assertEqual(self.sinc.ciclo(), 15)
        self.assertIn('eventos', self.corpo())
        self.assertEqual(len(self.corpo()['resultados']), 1)
        # Sem mudança: não manda de novo até passar 60 s.
        self.sinc.ciclo()
        self.assertNotIn('eventos', self.corpo())
        self.estado['sac']['contagem']['aberto'] = 1  # mudou: manda
        self.sinc.ciclo()
        self.assertEqual(self.corpo()['eventos']['sac']['contagem']['aberto'], 1)
        self.sinc.ciclo()
        self.assertNotIn('eventos', self.corpo())
        self.sinc.ultimo_eventos -= filho_sync.EVENTOS_SEG
        self.sinc.ciclo()
        self.assertIn('eventos', self.corpo())

    def test_erros_do_evento(self):
        self.fake.acao.side_effect = [_ErroEvento('Já existe um anúncio em andamento.', 409), KeyError('segredo')]
        self.post.return_value = self.resposta([
            {'id': 1, 'tipo': 'evento', 'dados': {'acao': 'natal_anunciar', 'dados': {}}},
            {'id': 2, 'tipo': 'evento', 'dados': {'acao': 'sac_status', 'dados': 'lixo'}}])
        with patch.object(filho_sync, '_log') as log:
            self.sinc.ciclo()
        self.assertEqual(self.fake.acao.call_args.args, ('sac_status', {}))
        self.assertEqual(self.sinc.resultados, [
            {'id': 1, 'status': 'erro', 'resultado': {'erro': 'Já existe um anúncio em andamento.'}},
            {'id': 2, 'status': 'erro', 'resultado': {'erro': 'Falha ao executar no bot. Tente de novo.'}}])
        self.assertIn('KeyError', log.call_args.args[0])
        self.assertTrue(self.sinc.forcar_eventos)

    def test_sem_eventos_loja_degrada(self):
        sys.modules['eventos_loja'] = None  # import falha
        self.post.return_value = self.resposta([{'id': 1, 'tipo': 'evento', 'dados': {'acao': 'config', 'dados': {}}}])
        with patch.object(filho_sync, '_log'):
            self.assertEqual(self.sinc.ciclo(), 15)
        self.assertNotIn('eventos', self.corpo())
        self.assertEqual(self.sinc.resultados[0]['status'], 'erro')
        self.assertIn('Ano-Novo/SAC', self.sinc.resultados[0]['resultado']['erro'])

    def test_retrato_grande_tenta_com_limite_menor(self):
        grande = _estado(sac={'itens': [{'texto': 'x' * 1000}] * 1000, 'contagem': {}})
        self.fake.estado = Mock(side_effect=lambda limite=200: grande if limite == 200 else self.estado)
        self.post.return_value = self.resposta()
        self.sinc.ciclo()
        self.assertEqual(self.corpo()['eventos'], self.estado)
        self.fake.estado.assert_called_with(limite=50)


if __name__ == '__main__':
    unittest.main()
