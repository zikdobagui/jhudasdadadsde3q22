# Bot Filho com Estoque Central

O bot filho usa o mesmo codigo do bot principal, mas com o estoque apontando para a API do bot central.

No `settings/credenciais.json` do bot filho, preencha:

```json
{
  "central_stock_api_url": "https://vendasdoramon.squareweb.app",
  "central_stock_api_key": "MESMA_CHAVE_stock_api_key_DO_BOT_CENTRAL",
  "child_bot_id": "cliente-001"
}
```

Quando esses campos estiverem preenchidos:

- a listagem de produtos usa `GET /api/stock`;
- a consulta de quantidade usa `GET /api/stock`;
- a venda usa `POST /api/stock/reserve`;
- o login vendido e removido do estoque do bot central antes da entrega;
- `database/acessos.json` local deixa de ser necessario para venda.

O bot central continua usando o estoque local normalmente. Nele, deixe `central_stock_api_url` e `central_stock_api_key` vazios.

## Loja web dos filhos gerenciados

Filhos executados na mesma máquina do Pai usam o domínio HTTPS existente em
`/loja/BF-XXXXXXXX/`. O gerenciador fornece `BOTPAI_PAINEL_URL`; o filho inicia
uma porta interna em `127.0.0.1` e a informa ao Pai durante a sincronização.
O botão **ABRIR LOJA** aparece no `/start` depois que a loja inicia.

O proxy bloqueia os painéis de administração e revenda. Cada loja usa suas próprias
contas, saldo, estoque e configuração de pagamento; login e cache do navegador
ficam separados por loja. Sem sincronização por 120 segundos, com licença inativa
ou com o filho desligado, o endereço mostra uma página de indisponibilidade.
A consulta de disponibilidade tem cache de até cinco segundos.

Filhos hospedados em outra máquina continuam com o catálogo do Telegram e não
anunciam portas ao proxy local. A loja web compartilhada exige o gerenciador local.

As novidades para os administradores ficam em `novidades.py`. Acrescente um item
com ID único a cada mudança; o estado de envio fica em `database/novidades_avisadas.json`,
fora do Git. O aviso técnico antigo do atualizador foi removido.

## Estoque da RL STORE (API externa)

No painel do bot filho, aba **Loja**, escolha **RL STORE (API)** em "Origem dos
produtos" e cole a chave criada na página de revenda deles. A chave é testada
antes de salvar e nunca volta ao navegador. Cada venda usa o saldo do dono na RL;
sem saldo os produtos continuam na loja, mas a venda é recusada sem cobrar o
cliente e o dono recebe um aviso no Telegram.

**Estoque central + RL STORE** junta as duas APIs. Produto com o mesmo nome nas duas
é vendido pela de menor custo; quando acaba, ou falta saldo na RL, vale o da outra. Se uma API cair, a
outra continua vendendo.

O código fica em `estoque_rl.py`. Toda compra grava um `pedido_id` em
`database/rl_pendentes.json` antes da chamada; se a resposta se perder, a próxima
venda do mesmo produto repete o número e recebe o login já pago. Trocar o dono do
bot remove a chave salva.
