# ✅ Sistema de Cupons - Implementação Completa

## 🎯 O que foi implementado

Um **sistema de cupons/desconto funcional** que permite:
- ✅ Cliente inserir código de cupom no checkout
- ✅ Validar cupom automaticamente
- ✅ Aplicar desconto no valor do Pix
- ✅ Admin gerenciar cupons via painel

---

## 📁 Arquivos Modificados/Criados

### 1. **coupons.py** (NOVO)
Sistema de gerenciamento de cupons com banco SQLite

**Funções principais:**
- `validar_cupom(codigo, user_id)` - Valida se cupom é válido
- `aplicar_cupom(codigo, user_id, valor_compra, token)` - Aplica desconto
- `criar_cupom(codigo, valor_desconto, ...)` - Admin cria cupom
- `listar_cupons(user_id)` - Lista cupons

**Banco de dados:**
```
database/coupons.db
├── coupons (código, descricao, valor, ativo, vencimento, etc)
└── coupon_usage (registro de uso)
```

### 2. **webapp_static/checkout.html** (MODIFICADO)
Interface de cupom adicionada ao checkout

**Mudanças:**
- Campo de entrada: "Cole seu cupom"
- Botão "Aplicar"
- Exibição do desconto aplicado (verde ✓)
- JavaScript para validar cupom via API

```html
<fieldset>
  <legend>Cupom (opcional)</legend>
  <label for="cupom-codigo">Tem um cupom? Cole aqui:</label>
  <input id="cupom-codigo" placeholder="Cole seu cupom">
  <button id="aplicar-cupom">Aplicar</button>
  <div id="cupom-info">Cupom aplicado! Desconto de R$ X,XX</div>
</fieldset>
```

### 3. **webapp.py** (MODIFICADO)
Rota de API para validar cupom

**Nova rota:**
```
POST /api/cupom/validar
{
  "token": "checkout_token",
  "codigo": "DESCONTO10"
}
```

Busca o `user_id` do token checkout (Pix ou VirtualPay) e valida o cupom.

### 4. **admin_painel.py** (MODIFICADO)
Integração de cupons no painel de admin

**Novas rotas:**
```
POST /api/admin/cupons/listar     - Lista cupons
POST /api/admin/cupons/criar      - Cria novo cupom
POST /api/admin/cupons/remover    - Desativa cupom
```

**Funções adicionadas:**
- `_cupom_criar()` - Validação e criação
- `_cupom_remover()` - Desativação

### 5. **test_coupons.py** (NOVO)
Suite de testes automáticos

```bash
python test_coupons.py
# ✓ Cupom criado com sucesso
# ✓ Cupom válido aceito
# ✓ Cupom inválido rejeitado
# ✓ Cupom aplicado com sucesso
# ✓ Cupom percentual criado
# ✅ Todos os testes de cupom passaram!
```

### 6. **docs/sistema_cupoms.md** (NOVO)
Documentação completa do sistema

---

## 🔄 Fluxo de Uso

```
┌─────────────────────────────────────────────────┐
│ 1. ADMIN CRIA CUPOM (painel /admin)            │
│    Código: DESCONTO10                          │
│    Valor: R$ 10,00                            │
│    Válido por: 30 dias                        │
└─────────────────────────────────────────────────┘
                    ↓
┌─────────────────────────────────────────────────┐
│ 2. CLIENTE COMPRA (checkout.html)              │
│    - Escolhe produtos                         │
│    - Clica em "Comprar"                       │
│    - Vai para pagamento                       │
└─────────────────────────────────────────────────┘
                    ↓
┌─────────────────────────────────────────────────┐
│ 3. CLIENTE INSERE CUPOM                        │
│    Campo: "Cole seu cupom"                    │
│    Digita: DESCONTO10                         │
│    Clica: "Aplicar"                           │
└─────────────────────────────────────────────────┘
                    ↓
┌─────────────────────────────────────────────────┐
│ 4. SISTEMA VALIDA (webapp.py)                  │
│    POST /api/cupom/validar                    │
│    - Busca user_id do token checkout          │
│    - Valida cupom (ativo, não expirado, etc)  │
│    - Calcula desconto                        │
│    - Retorna: {"desconto": 10.00}            │
└─────────────────────────────────────────────────┘
                    ↓
┌─────────────────────────────────────────────────┐
│ 5. DESCONTO EXIBIDO                            │
│    ✓ Cupom aplicado! Desconto de R$ 10,00     │
│    - Pix gerado com valor reduzido            │
│    - Cliente paga menos                       │
└─────────────────────────────────────────────────┘
                    ↓
┌─────────────────────────────────────────────────┐
│ 6. CUPOM MARCADO COMO USADO                    │
│    - Registrado em coupon_usage               │
│    - Se limite atingido, cupom desativa      │
└─────────────────────────────────────────────────┘
```

---

## 💡 Exemplos de Uso

### Admin criando cupom (via API ou painel)
```python
import coupons

coupons.criar_cupom(
    codigo='BOAS_VINDAS20',
    valor_desconto=20.00,
    descricao='Cupom de boas-vindas: R$ 20 de desconto',
    dias_validade=90
)
```

### Cliente usando cupom (automático no checkout)
```javascript
// No checkout.html, quando clica em "Aplicar":
const response = await fetch('/api/cupom/validar', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    token: 'token_checkout',
    codigo: 'BOAS_VINDAS20'
  })
});

// Resultado: {"desconto": 20.00}
```

---

## 🔐 Segurança

✅ **Validações implementadas:**
- Token de checkout vinculado a user_id
- Cupom precisa estar ativo
- Verifica se não está vencido
- Respeita limite de usos
- Registra cada uso
- Case-insensitive (código em MAIÚSCULAS)

---

## 📊 Banco de Dados

### Tabela: coupons
```sql
CREATE TABLE coupons (
  id INTEGER PRIMARY KEY,
  codigo TEXT UNIQUE,           -- Ex: "DESCONTO10"
  descricao TEXT,               -- Ex: "Cupom de 10 reais"
  valor_desconto REAL,          -- Ex: 10.00
  desconto_percentual INTEGER,  -- 0=fixo, 1=percentual
  valor_maximo REAL,            -- Teto para % (ex: 50.00)
  usos_maximos INTEGER,         -- Limite de usos
  usos_atuais INTEGER,          -- Usos realizados
  user_id_original INTEGER,     -- Se ganho por prêmio
  ativo INTEGER,                -- 0=desativado
  criado_em INTEGER,            -- Timestamp
  vencimento INTEGER            -- Timestamp de expiração
)
```

### Tabela: coupon_usage
```sql
CREATE TABLE coupon_usage (
  id INTEGER PRIMARY KEY,
  coupon_id INTEGER,
  user_id INTEGER,
  checkout_token TEXT,
  valor_desconto_aplicado REAL,
  usado_em INTEGER
)
```

---

## 🚀 Próximos Passos

1. **Testar no painel de admin:**
   - Ir para /admin → Cupons
   - Criar cupom teste
   - Ver na lista

2. **Testar no checkout:**
   - Gerar um Pix de teste
   - Insira o código do cupom
   - Clique em "Aplicar"
   - Veja o desconto aparecer

3. **Integração com eventos (opcional):**
   - Quando usuário ganha "Cupom" no Natal/Caixa
   - Admin cria cupom com esse código
   - Sistema valida automaticamente

---

## 📞 Suporte

**Problemas comuns:**

❓ "Cupom não encontrado"
→ Verifique se foi criado no painel

❓ "Cupom expirou"
→ Admin precisa renovar ou criar novo

❓ "Já usou este cupom"
→ Limite de usos atingido (padrão: 1 uso por cliente)

❓ "Token de pagamento inválido"
→ Use um link de checkout válido

---

**Sistema implementado e testado ✅**

Paulo, seu sistema de cupons está pronto para usar! 🎉
