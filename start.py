import os
import subprocess
import sys
import time
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(BASE_DIR, 'settings', 'credenciais.json')


def auto_update():
    """True se baixou código novo."""
    try:
        return subprocess.run([sys.executable, 'auto_update.py'], cwd=BASE_DIR, check=False).returncode == 0
    except Exception as exc:
        print(f"[AUTO-UPDATE] Falha ao executar: {exc}")
        return False


def iniciar_api():
    return subprocess.Popen(
        [sys.executable, 'api_catalogo.py'],
        cwd=BASE_DIR
    )


def iniciar_bot():
    return subprocess.Popen(
        [sys.executable, 'bot.py'],
        cwd=BASE_DIR
    )


def proxima_espera(espera, durou):
    """Espera antes de religar o bot: 3 s; dobra (até 60 s) só se ele cair logo depois de subir."""
    return 3 if espera is None or durou >= 60 else min(espera * 2, 60)


def hospedagem_local_ativada():
    try:
        with open(os.path.join(BASE_DIR, 'settings', 'botpai.json'), encoding='utf-8-sig') as f:
            return json.load(f).get('hospedar_local') is True
    except (OSError, ValueError):
        return False


def iniciar_hospedagem_local():
    return subprocess.Popen([sys.executable, '-u', 'bot_pai/gerenciador.py', '--local'], cwd=BASE_DIR)


def credenciais_disponiveis():
    return os.path.isfile(CREDENTIALS_FILE)


def encerrar(processos):
    for processo in processos:
        if processo and processo.poll() is None:
            try:
                processo.terminate()
            except Exception:
                pass
    for processo in processos:
        if processo and processo.poll() is None:
            try:
                processo.wait(timeout=10)
            except subprocess.TimeoutExpired:
                processo.kill()
            except Exception:
                pass


def start_scripts():
    processos = []
    try:
        auto_update()

        # O site e o painel agora sobem DENTRO do bot (site_ponte.py / webapp.py, porta 80).
        # O api_catalogo.py (mini app antigo) não é mais iniciado para não disputar a porta 80.
        if not credenciais_disponiveis():
            print('ERRO DE CONFIGURAÇÃO: settings/credenciais.json não foi encontrado.')
            print('Envie esse arquivo privado para a pasta settings/ da aplicação SquareCloud.')
            print('Use settings/credenciais.example.json apenas como modelo; nunca o use com os placeholders.')
            return

        bot_process = iniciar_bot()
        processos.append(bot_process)
        print('[BOT] Bot principal iniciado.')

        # O update_usernames.py não é mais iniciado: ele regravava os arquivos dos clientes por
        # fora do bot (risco de perder saldo e compras) e, se parasse, encerrava tudo. O bot já
        # atualiza o nome de cada cliente em sync_telegram_username().
        bot_iniciado_em = time.monotonic()
        espera = None
        runner = None
        proxima_tentativa = 0

        while True:
            retorno = bot_process.poll()
            if retorno is not None:
                # Religa só o Bot Pai. Os filhos seguem no ar enquanto ele volta.
                espera = proxima_espera(espera, time.monotonic() - bot_iniciado_em)
                motivo = ' (morto pelo sistema: provável falta de memória)' if retorno in (-9, 137) else ''
                print(f'[START] Bot principal parou com código {retorno}{motivo}. Religando em {espera}s.', flush=True)
                time.sleep(espera)
                if auto_update() and runner is not None and runner.poll() is None:
                    encerrar([runner])  # código novo: os filhos sobem de novo já atualizados
                bot_process = iniciar_bot()
                bot_iniciado_em = time.monotonic()
                processos = [p for p in (bot_process, runner) if p is not None]
            hospedar_local = hospedagem_local_ativada()
            if not hospedar_local and runner is not None and runner.poll() is None:
                runner.terminate()
                runner = None
            if hospedar_local and (runner is None or runner.poll() is not None) and time.monotonic() >= proxima_tentativa:
                try:
                    runner = iniciar_hospedagem_local()
                    processos = [bot_process, runner]
                    print('[BOTPAI] Gerenciador local iniciado. Os filhos usam a hospedagem deste servidor.', flush=True)
                except Exception as exc:
                    print(f'[BOTPAI] Falha ao iniciar o gerenciador: {type(exc).__name__}', flush=True)
                proxima_tentativa = time.monotonic() + 15
            time.sleep(2)

    except KeyboardInterrupt:
        print('[START] Encerrando processos...')
    finally:
        encerrar(processos)


if __name__ == '__main__':
    start_scripts()
