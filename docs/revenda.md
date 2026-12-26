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

## Percentual ou valor fixo

No catálogo, use **Uma regra para todos os produtos** e selecione porcentagem
sobre o custo ou lucro fixo por produto. Exemplo: custo de R$ 10 e margem de
20% resultam em R$ 12; lucro fixo de R$ 5 resulta em R$ 15. Clique em
**Aplicar a todos os produtos** para salvar. A regra vale para o catálogo inteiro
da conta autenticada, incluindo produtos novos e custos atualizados. Ela
substitui os ajustes individuais anteriores. Com lucro fixo, cada produto ainda pode
receber um preço individual, que prevalece até a regra geral ser aplicada de novo.
Com porcentagem, os preços individuais ficam bloqueados.
Até salvar a regra geral, os preços anteriores continuam.
A API `/api/revenda/regra-geral` aceita `modo` (`percentual` ou `acrescimo`) e `valor`.
O endpoint `/api/revenda/preco` recusa alterações (409) enquanto a regra geral for percentual.

No bot Telegram, o administrador encontra **Alterar Comissão %** e
**Comissão fixa R$** em **Configurar indicações**. Salvar um valor ativa o modo
correspondente. A comissão é paga por recarga aprovada do indicado: percentual
sobre o valor recarregado ou valor fixo por recarga. A configuração percentual
existente é preservada até ser alterada; não há comissão nova por compra.
O perfil do site e o menu de afiliados do Telegram exibem a mesma regra.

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
