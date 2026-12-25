"""Entrada licenciada do bot filho; não executa o bot sem validação remota."""
import json
import os
from pathlib import Path
import runpy
import threading
import time
import requests


def informar_estado(fase, codigo=''):
    path = Path('.estado.json')
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps({'fase': fase, 'codigo': str(codigo)[:30],
                                'pronto': fase == 'conectado', 'atualizado_em': time.time()}), encoding='utf-8')
    os.replace(temp, path)


class LicencaRecusada(RuntimeError):
    """O servidor respondeu e negou a licença (diferente de uma falha de rede)."""


def consultar(config):
    resposta = requests.post(config['api_url'] + '/api/botpai/licenca',
                              json={k: config[k] for k in ('bot_id', 'segredo', 'runner_id')},
                              timeout=(8, 15))
    resposta.raise_for_status()
    dados = resposta.json()
    if not dados.get('valido'):
        raise LicencaRecusada('Licenca indisponivel, vencida ou desligada.')
    # A diferença é calculada com o relógio do servidor, não com a data do PC.
    limite = min(float(dados['expira_em']), float(dados.get('lease_ate', dados['expira_em'])))
    restante = limite - float(dados['servidor_em'])
    if restante <= 0:
        raise LicencaRecusada('Licenca vencida.')
    return restante


def travar_instancia():
    lock = open('.processo.lock', 'a+b')
    if os.name == 'nt':
        import msvcrt
        lock.seek(0)
        lock.write(b'0')
        lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    return lock


def main():
    lock = travar_instancia()
    informar_estado('iniciando')
    config = json.loads(Path('licenca.json').read_text(encoding='utf-8'))
    restante = consultar(config)
    limite = [time.monotonic() + restante]

    def vigiar():
        while True:
            time.sleep(min(1, max(0.01, limite[0] - time.monotonic())))
            if time.monotonic() >= limite[0]:
                print('[LICENCA] Concessao encerrada sem renovacao. Encerrando o bot.', flush=True)
                os._exit(3)

    def revalidar():
        while True:
            time.sleep(20)
            try:
                restante_atual = consultar(config)
                limite[0] = time.monotonic() + restante_atual
            except LicencaRecusada as erro:
                # Todas as threads do motor param, inclusive verificadores de pagamento.
                print(f'[LICENCA] {erro} Encerrando o bot.', flush=True)
                os._exit(3)
            except Exception as erro:
                # Servidor lento ou fora por instantes (ex.: durante uma venda): segue até o fim
                # da concessão já confirmada; vigiar() encerra se ela acabar sem renovação.
                print(f'[LICENCA] Falha temporaria ao confirmar ({type(erro).__name__}).', flush=True)

    threading.Thread(target=vigiar, daemon=True, name='licenca').start()
    threading.Thread(target=revalidar, daemon=True, name='licenca-api').start()
    os.environ['BOTPAI_FILHO'] = '1'
    try:
        runpy.run_path('bot.py', run_name='__main__')
    except BaseException:
        informar_estado('falha_inicializacao')
        raise
    finally:
        lock.close()


if __name__ == '__main__':
    main()
