# Área de revenda

Acesse `/revenda` no mesmo domínio da loja. A página inicial também tem um link
para essa área. Ela reutiliza o login da loja (Telegram Mini App ou sessão do site).

## O que está disponível

- Catálogo e saldo reais da loja, com pesquisa de produtos.
- Nome da loja e preços de revenda salvos separadamente para cada conta.
- Oferta para copiar e compartilhar com o cliente.
- Compra de um acesso pelo custo exibido, usando o fluxo existente de saldo e entrega.
- Histórico das compras da conta; não representa vendas confirmadas a terceiros.
- Solicitação de aluguel mensal com nome da loja e usuário opcional do bot.
- Administradores veem a aba **Solicitações** dentro de `/revenda` e podem marcar
  um pedido como em contato, concluído ou cancelado.
- Bots já cadastrados em `bot_pai/data/bots.json` aparecem para seu `owner_id`,
  quando esse cadastro está na mesma instalação. Tokens não são retornados.

Os dados da área ficam na tabela `site_revenda` do banco existente. Não há
necessidade de criar credenciais ou compartilhar tokens para usar a página.

## Aluguel e ativação

O preço mensal ainda será definido pelo dono. Solicitar aluguel não cobra saldo,
não inicia processos e não vincula automaticamente um token. A equipe recebe
o pedido na aba administrativa, combina o valor e configura o bot no fluxo
do bot pai. Marcar o atendimento como concluído não liga um bot.

Os preços salvos aqui são usados nas ofertas copiadas. Aplicá-los ao bot filho,
provisionar hospedagem e automatizar cobrança/renovação são etapas seguintes.
O lucro mostrado é `preço de revenda - custo atual`, uma estimativa por unidade.
Se o custo subir, o preço exibido é ajustado ao custo para não sugerir prejuízo.

## Rotas

As rotas abaixo usam `POST` JSON e o mesmo `token` de sessão ou `initData` da loja:

| Rota | Finalidade |
| --- | --- |
| `/api/revenda` | Resumo, catálogo, histórico e bots da conta autenticada |
| `/api/revenda/configurar` | Salvar `loja` |
| `/api/revenda/preco` | Salvar `nome` do produto e `preco` |
| `/api/revenda/alugar` | Solicitar aluguel com `loja` e `username` opcional |
| `/api/admin/revenda` | Listar solicitações; exige administrador |
| `/api/admin/revenda/status` | Atualizar `uid` e `status`; exige administrador |

As compras usam `/api/comprar`, com confirmação explícita antes de debitar.

## Validação

`python -m unittest test_revenda test_webapp_global -q`

O navegador foi validado com respostas simuladas, sem cobrar saldo ou iniciar
bots: 1440×900 e 390×844, busca vazia, salvar preço, compra/entrega, solicitar
aluguel, salvar loja, estados de login/erro, consulta parcial, teclado e nomes
longos. As capturas ficam localmente em `artifacts/revenda/`.
