# Cupons de desconto

O cupom vale na **compra de produtos** (débito do saldo). A recarga por Pix não usa cupom.

## Onde o cliente usa
- **Bot (Telegram):** Carrinho → "🏷️ Adicionar Cupom" → digita o código. O carrinho mostra o desconto e o total; "❌ Remover Cupom" tira.
- **Loja web / Mini App:** campo "Cupom" no carrinho.
- Compra direta de um item só ("Comprar Direto", compra inline e "comprar agora" no site) **ainda não aceita cupom**.

## Onde o dono gerencia
- **Bot Pai:** painel `/admin` → aba "🏷️ Cupons".
- **Bot filho:** painel do Bot Pai (`/botpai`) → aba Natal → cartão "Cupons de desconto". Cada filho tem o próprio `database/coupons.db`.

## Regras
- Tipo fixo (R$) ou percentual (até 100%, com teto opcional em R$).
- Limite de usos total (vazio = ilimitado) e por cliente (padrão 1).
- Validade em dias. O desconto nunca passa do total.
- O resgate é atômico. Se a compra falhar, o uso é estornado e o crédito do desconto é desfeito. Se for parcial, o desconto fica proporcional no bot; no site o cupom é devolvido.

## Código
`coupons.py`: `criar_cupom`, `validar_cupom`, `resgatar_cupom`, `estornar_cupom`, `listar_cupons`, `desativar_cupom`.
Testes: `python -m unittest test_coupons` (usam banco temporário).
