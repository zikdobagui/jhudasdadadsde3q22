# -*- coding: utf-8 -*-
"""Impede que o erro de um atendimento (ex.: uma venda) pare o recebimento de mensagens.

No pyTelegramBotAPI, uma exceção comum dentro de um handler encerra o polling. O bot só
voltava depois de uma espera crescente, e parecia ter caído logo depois da venda.
"""
import re
import threading
import time
import traceback

THREADS_ATENDIMENTO = 4
ESPERA_INICIAL = 3
ESPERA_MAXIMA = 60
TEMPO_ESTAVEL = 60

_RE_TOKEN = re.compile(r'\d{6,}:[A-Za-z0-9_-]{20,}')


def sem_token(texto):
    """Erros de rede trazem a URL da API com o token do bot: nunca vai para o log."""
    return _RE_TOKEN.sub('<token>', str(texto))


class ErrosDeAtendimento:
    """exception_handler do telebot: registra o erro do handler e mantém o polling vivo."""

    def handle(self, erro):
        # Erro do próprio polling chega pela thread principal e segue o tratamento normal
        # (espera e reconexão); só o que veio de um atendimento é absorvido aqui.
        if threading.current_thread() is threading.main_thread():
            return False
        detalhe = ''.join(traceback.format_exception(type(erro), erro, erro.__traceback__))
        print('[BOT] Erro em um atendimento (o bot segue no ar):\n' + sem_token(detalhe), flush=True)
        return True


def proxima_espera(espera, inicio, agora=None):
    """Espera antes de reconectar: volta ao mínimo se o polling ficou estável antes de cair."""
    agora = time.monotonic() if agora is None else agora
    return ESPERA_INICIAL if agora - inicio >= TEMPO_ESTAVEL else espera
