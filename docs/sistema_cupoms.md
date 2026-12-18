# 🏷️ Sistema de Cupons para Compras

O sistema de cupons permite que clientes usem códigos de desconto no checkout da loja.

## 📋 Como Funciona

1. **Admin cria um cupom** via painel (`/admin`)
2. **Cliente recebe o código** (via evento, promoção, etc)
3. **Cliente usa no checkout** digitando o código na aba "Cupom (opcional)"
4. **Desconto é aplicado** no valor do Pix

## 🎯 Para o Admin

### Criar Cupom
1. Acesse o painel de admin (`/admin`)
2. Vá para **Cupons** → **Criar Cupom**
3. Preencha:
   - **Código**: ex `DESCONTO10` (único, sem espaços)
   - **Valor**: ex `10.00` (desconto em reais)
   - **Descrição**: ex `Cupom de 10 reais - Válido até 31/12`
   - **Dias de validade**: padrão 30 dias

Exemplo: Cupom de **R$ 10,00** de desconto direto

### Listar Cupons
Acesse **Cupons** → **Listar** para ver todos os cupons ativos

### Desativar Cupom
Acesse **Cupons** → **Remover** e digite o código

## 💳 Para o Cliente

### Usar Cupom no Checkout

1. Clique no link de pagamento (Pix/Cartão)
2. Na seção **"Cupom (opcional)"**, cole seu código
3. Clique em **"Aplicar"**
4. Se válido, verá: ✓ Cupom aplicado! Desconto de R$ X,XX
5. Continue com o pagamento

O desconto será automático no valor do Pix gerado.

## 🗂️ Arquitetura

```
coupons.py
├── Tabela: coupons
│   ├── codigo (único)
│   ├── valor_desconto
│   ├── descricao
│   ├── ativo (0/1)
│   ├── criado_em
│   └── vencimento
│
└── Tabela: coupon_usage
    ├── coupon_id
    ├── user_id
    ├── checkout_token
    └── usado_em
```

### Endpoints

**POST /api/cupom/validar**
```json
{
  "token": "checkout_token_aqui",
  "codigo": "DESCONTO10"
}
```

Resposta:
```json
{
  "desconto": 10.00
}
```

**POST /api/admin/cupons/criar** (admin)
```json
{
  "codigo": "DESCONTO10",
  "valor": 10.00,
  "descricao": "Cupom de 10 reais",
  "dias_validade": 30
}
```

**POST /api/admin/cupons/listar** (admin)
Retorna lista de todos os cupons

**POST /api/admin/cupons/remover** (admin)
```json
{
  "codigo": "DESCONTO10"
}
```

## 📱 Integração com Eventos

Quando um cliente ganha um "Cupom" como prêmio do evento (Natal, Caixa Surpresa):
1. O prêmio contém o código do cupom
2. Admin cria o cupom com esse código
3. Sistema valida e aplica automaticamente

## 🔒 Validações

- Cupom deve estar ativo
- Cupom não pode estar vencido
- Cupom não pode ter ultrapassado limite de usos
- Código é case-insensitive (transformado em MAIÚSCULAS)
- Máx 100 caracteres no código

## 📊 Exemplo de Uso

```python
import coupons

# Admin cria cupom
coupons.criar_cupom(
    codigo='BOAS_VINDAS20',
    valor_desconto=20.00,
    descricao='Cupom de boas-vindas: R$ 20 de desconto',
    dias_validade=90
)

# Cliente valida
resultado = coupons.validar_cupom('BOAS_VINDAS20', user_id=123)
# {'valido': True, 'desconto': 20.00, 'mensagem': '✓ Cupom válido! ...'}

# Cliente aplica
desconto = coupons.aplicar_cupom(
    'BOAS_VINDAS20', 
    user_id=123, 
    valor_compra=100.00,
    checkout_token='abc123'
)
# 20.0
```

## 🧪 Testes

Execute:
```bash
python test_coupons.py
```

Verifica:
- ✓ Criação de cupom
- ✓ Validação
- ✓ Aplicação
- ✓ Cupom percentual
- ✓ Expiração

---

**Suporte**: Para dúvidas, consulte o painel de admin ou contate o desenvolvedor.
