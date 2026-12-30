# NexGet — Pix

No painel de pagamentos do bot, use **NexGet: credenciais** e informe `Authorization | X-API-Secret`. Informe o token com ou sem o prefixo Bearer; o código monta `Authorization: Bearer TOKEN` e remove espaços externos do token e secret, conforme https://api.nexget.com.br/documentation. Depois selecione **Usar NexGet Pix**. Também é possível configurar e selecionar NexGet no painel web.

A integração cria somente Pix; não oferece cartão, boleto, saque ou split. As outras gateways continuam disponíveis para seleção pelo administrador. As credenciais existentes não são alteradas automaticamente.

As cobranças pelo bot e pelo site usam como pagador o nome e CPF definidos no painel ou no `/pagador`. Sem ele, usam uma pessoa sorteada da lista `pessoa` em `pessoas.json` (campos `nome` e `cpf`), sem pedir cadastro ao cliente. Os bots filhos da hospedagem da equipe recebem uma cópia do `pessoas.json` do Bot Pai a cada início; esse arquivo não entra no backup do filho nem no pacote para máquina externa. Entradas sem nome ou com CPF que não tenha 11 dígitos são ignoradas. Se nenhuma for válida, nenhuma requisição é enviada à NexGet. Quando o Pix não é gerado, o dono recebe o motivo no bot, sem credenciais nem dados do pagador. A API pode rejeitar os dados na validação.

A consulta autenticada ocorre a cada 15 segundos por até 3 minutos em cada execução do verificador. Somente `paid` libera saldo e bônus pelo fluxo existente, com gravação idempotente do crédito. `pending` e `processing` aguardam; `failed`, `expired` e `refunded` encerram sem crédito; o cliente é avisado, mas o ADM não recebe mais um aviso por Pix não pago ou expirado. Uma cobrança já creditada não tem seu saldo revertido automaticamente por estorno posterior. Cobranças pendentes são retomadas no reinício. Uma falha de consulta não é interpretada como aprovação ou expiração.

Cada criação envia uma Idempotency-Key única. O POST não é repetido automaticamente após falha de rede; consulte o painel NexGet antes de criar outra cobrança se a resposta se perder. A imagem QR é gerada localmente a partir do Pix copia e cola retornado pela API.

Testes locais: `python -m unittest test_nexget -v`. As requisições são simuladas; a validação real exige credenciais NexGet e uma cobrança de teste. Contrato implementado conforme documentação fornecida pelo usuário.
