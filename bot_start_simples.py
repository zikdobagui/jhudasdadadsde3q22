"""Bot isolado para testar /start. Configure TELEGRAM_BOT_TOKEN para iniciar."""
import logging
import os
import time

import telebot


def main():
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    if not token:
        raise SystemExit('Defina a variavel TELEGRAM_BOT_TOKEN com o token do bot.')

    # Evita que excecoes da biblioteca exponham URLs contendo o token.
    telebot.logger.setLevel(logging.CRITICAL)
    bot = telebot.TeleBot(token)

    @bot.message_handler(commands=['start'])
    def start(message):
        bot.reply_to(message, 'Estou online! O comando /start funcionou.')
        print('[START] Resposta enviada.', flush=True)

    while True:
        try:
            me = bot.get_me()
            print(f'[BOT] Conectado como @{me.username}. Envie /start.', flush=True)
            bot.remove_webhook()
            bot.polling(non_stop=False, timeout=20, long_polling_timeout=20)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            codigo = getattr(exc, 'error_code', None)
            print(f'[BOT] Falha: {type(exc).__name__}; HTTP/API={codigo}. Nova tentativa em 5s.', flush=True)
            time.sleep(5)


if __name__ == '__main__':
    main()
