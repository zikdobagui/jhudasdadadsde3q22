# VirtualPay

O botao Pagar abre um checkout do proprio bot com Pix e cartao de credito em 1 vez. Pix usa `type=deposit` / `payment_method=pix`; cartao usa `type=charge` / `payment_method=credit_card`, conforme a API v2. Nao e um checkout hospedado pela VirtualPay.

## Configurar

1. No painel VirtualPay, abra Desenvolvedores > Credenciais e IPs e gere Client ID e Client Secret.
2. No painel do bot, abra Pagamentos > VirtualPay: credenciais; ou no painel web abra Pagamentos > VirtualPay > Chaves.
3. Para o botao Pagar, configure a URL publica HTTPS do servidor existente em `settings/webapp.json` (campo `url`) ou na variavel `WEBAPP_URL`. O dominio precisa apontar para o servidor da loja. Sem HTTPS configurado, o bot envia QR Code e copia e cola no chat.
4. Reinicie o bot para carregar o codigo novo. Selecione Usar VirtualPay no painel.
5. Confirme no painel/suporte VirtualPay que a carteira de cartao de credito esta habilitada para suas credenciais. Use `/pix 10` ou o deposito automatico. Em conversas privadas, Pagar usa um Web App do Telegram; em grupos, abre o link normal. Se necessario, habilite/configure o dominio do Web App no BotFather.

Exemplo de configuracao (nao troque as demais chaves):

```json
"gateway_pagamento": {
  "selecionada": "virtualpay",
  "virtualpay": {"client_id": "SEU_CLIENT_ID", "client_secret": "SEU_CLIENT_SECRET"}
}
```

O bot consulta a transacao a cada 15 segundos por ate 24 horas e valida ID, tipo, moeda, metodo e valor bruto antes de creditar saldo e bonus. O credito e o registro de pagamento sao gravados juntos e protegidos contra repeticao. O checkout persiste em `database/virtualpay.db`; preserve esse arquivo e os JSONs dos usuarios nos backups. Cobrancas pendentes criadas nas ultimas 24 horas sao retomadas ao reiniciar o servidor da loja. Pagamentos posteriores a essa janela exigem conciliacao no painel da operadora.

## Cartao de credito

O cliente escolhe Cartao no checkout HTTPS, informa titular, CPF/CNPJ, numero, validade, CVV e endereco de cobranca. O valor vem do pedido salvo no servidor; o navegador nao define valor nem parcelas. Dados pessoais e dados do cartao passam em memoria para a VirtualPay e nao sao gravados no banco nem nos logs desta integracao. Mantenha o proxy/servidor sem captura de corpos de requisicoes nessa rota e use infraestrutura adequada ao processamento de cartoes.

O servidor guarda apenas o ID da tentativa e o estado de envio. Depois do envio, a tela oculta os outros meios para evitar outro pagamento. A confirmacao usa `GET /transactions/{uuid}`, conferindo tipo, metodo, moeda, valor e referencia antes de creditar. Pix e cartao usam o mesmo registro de credito do pedido, impedindo saldo duplicado.

Nao ha repeticao automatica da criacao de deposito ou cobranca: a documentacao nao garante idempotencia para esses fluxos. Apos timeout ou resposta inconclusiva, a tentativa de cartao fica bloqueada e deve ser conciliada pelo suporte no painel antes de outro pagamento. Se o processo cair antes de salvar o ID retornado pela operadora, tambem sera necessaria conciliacao manual. Tentativas com ID salvo sao retomadas pelo verificador existente.

Sem URL HTTPS configurada, permanece disponivel apenas o Pix enviado no chat. A habilitacao comercial do cartao e a aprovacao de cada compra dependem da VirtualPay/adquirente. Nao foram feitas cobrancas reais nos testes locais.

Documentacao: https://virtualpay.online/docs/referencia/transactions/create-transaction e https://virtualpay.online/docs/referencia/transactions/get-transaction

Testes locais: `python -m unittest test_virtualpay -v`. Usam respostas simuladas, sem criar cobrancas reais.
