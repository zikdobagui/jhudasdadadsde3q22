import os
import subprocess
import sys
import time
import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(BASE_DIR, 'settings', 'credenciais.json')


def auto_update():
    try:
        subprocess.run([sys.executable, 'auto_update.py'], cwd=BASE_DIR, check=False)
    except Exception as exc:
        print(f"[AUTO-UPDATE] Falha ao executar: {exc}")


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


def iniciar_atualizador_usernames():
    return subprocess.Popen(
        [sys.executable, 'update_usernames.py'],
        cwd=BASE_DIR
    )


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

        usernames_process = iniciar_atualizador_usernames()
        processos.append(usernames_process)
        print('[USERS] Atualizador de usernames iniciado.')

        runner = None
        proxima_tentativa = 0

        while True:
            for processo in (bot_process, usernames_process):
                retorno = processo.poll()
                if retorno is not None:
                    print(f'[START] Processo finalizou com código {retorno}. Encerrando os demais.')
                    encerrar(processos)
                    return
            hospedar_local = hospedagem_local_ativada()
            if not hospedar_local and runner is not None and runner.poll() is None:
                runner.terminate()
                runner = None
            if hospedar_local and (runner is None or runner.poll() is not None) and time.monotonic() >= proxima_tentativa:
                try:
                    runner = iniciar_hospedagem_local()
                    processos = [bot_process, usernames_process, runner]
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
