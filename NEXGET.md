# NexGet — Pix

No painel de pagamentos do bot, use **NexGet: credenciais** e informe `Authorization | X-API-Secret`. Copie o valor de Authorization exatamente como fornecido pela NexGet. Depois selecione **Usar NexGet Pix**. Também é possível configurar e selecionar NexGet no painel web.

A integração cria somente Pix; não oferece cartão, boleto, saque ou split. As outras gateways continuam disponíveis para seleção pelo administrador. As credenciais existentes não são alteradas automaticamente.

No primeiro /pix em conversa privada, o cliente informa `Nome completo | CPF ou CNPJ | email | telefone com DDD`. Os dados são armazenados localmente em `database/nexget.db` para novas cobranças, inclusive pelo site. O site exige esse cadastro prévio no bot. Proteja o arquivo de banco e seus backups, pois contêm dados pessoais.

A consulta autenticada ocorre a cada 15 segundos por até 24 horas em cada execução do verificador. Somente `paid` libera saldo e bônus pelo fluxo existente, com gravação idempotente do crédito. `pending` e `processing` aguardam; `failed`, `expired` e `refunded` encerram sem crédito. Uma cobrança já creditada não tem seu saldo revertido automaticamente por estorno posterior. Cobranças pendentes são retomadas no reinício. Uma falha de consulta não é interpretada como aprovação ou expiração.

Cada criação envia uma Idempotency-Key única. O POST não é repetido automaticamente após falha de rede; consulte o painel NexGet antes de criar outra cobrança se a resposta se perder. A imagem QR é gerada localmente a partir do Pix copia e cola retornado pela API.

Testes locais: `python -m unittest test_nexget -v`. As requisições são simuladas; a validação real exige credenciais NexGet e uma cobrança de teste. Contrato implementado conforme documentação fornecida pelo usuário.
