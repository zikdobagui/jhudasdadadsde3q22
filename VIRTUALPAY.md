# VirtualPay

A API v2 documentada fornece Pix (QR Code e copia e cola). O link usado aqui abre um checkout Pix do proprio bot, sem coletar cartao. Nao e um checkout hospedado pela VirtualPay.

## Configurar

1. No painel VirtualPay, abra Desenvolvedores > Credenciais e IPs e gere Client ID e Client Secret.
2. No painel do bot, abra Pagamentos > VirtualPay: credenciais; ou no painel web abra Pagamentos > VirtualPay > Chaves.
3. Para o botao Pagar, configure a URL publica HTTPS do servidor existente em `settings/webapp.json` (campo `url`) ou na variavel `WEBAPP_URL`. O dominio precisa apontar para o servidor da loja. Sem HTTPS configurado, o bot envia QR Code e copia e cola no chat.
4. Reinicie o bot para carregar o codigo novo. Selecione Usar VirtualPay no painel.
5. Use `/pix 10` ou o deposito automatico. Em conversas privadas, Pagar usa um Web App do Telegram; em grupos, abre o link normal. Se necessario, habilite/configure o dominio do Web App no BotFather.

Exemplo de configuracao (nao troque as demais chaves):

```json
"gateway_pagamento": {
  "selecionada": "virtualpay",
  "virtualpay": {"client_id": "SEU_CLIENT_ID", "client_secret": "SEU_CLIENT_SECRET"}
}
```

O bot consulta a transacao a cada 15 segundos por ate 24 horas e valida ID, tipo, moeda, metodo e valor bruto antes de creditar saldo e bonus. O credito e o registro de pagamento sao gravados juntos e protegidos contra repeticao. O checkout persiste em `database/virtualpay.db`; preserve esse arquivo e os JSONs dos usuarios nos backups. Cobrancas pendentes criadas nas ultimas 24 horas sao retomadas ao reiniciar o servidor da loja. Pagamentos posteriores a essa janela exigem conciliacao no painel da operadora.

Nao ha repeticao automatica da criacao de deposito: a API nao garante idempotencia para depositos. Apos timeout, consulte o painel antes de gerar outra cobranca.

Documentacao: https://virtualpay.online/docs/referencia/transactions/create-transaction e https://virtualpay.online/docs/referencia/transactions/get-transaction

Testes locais: `python -m unittest test_virtualpay -v`. Usam respostas simuladas, sem criar cobrancas reais.
