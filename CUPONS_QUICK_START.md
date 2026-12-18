# 🏷️ Sistema de Cupons - Quick Start

## ✅ Pronto para Usar!

Seu sistema de cupons foi instalado e testado com sucesso.

---

## 🚀 Como Usar

### 1️⃣ **Admin Cria Cupom** (Painel)

1. Acesse: `seu-site.com/admin`
2. Menu: **Cupons** → **Criar Cupom**
3. Preencha:
   - **Código:** `DESCONTO10` (sem espaços)
   - **Valor:** `10.00` (R$)
   - **Descrição:** `Cupom de boas-vindas` (opcional)
4. Clique: **Criar**

✓ Cupom está pronto!

### 2️⃣ **Cliente Usa Cupom** (Checkout)

1. Cliente gera um Pix de compra
2. Na aba **"Cupom (opcional)"**, cola o código: `DESCONTO10`
3. Clica: **Aplicar**
4. Vê: ✓ Cupom aplicado! Desconto de R$ 10,00
5. Paga o Pix com desconto

✓ Desconto aplicado automaticamente!

---

## 📁 Arquivos Instalados

```
✓ coupons.py                    - Sistema principal
✓ test_coupons.py              - Testes automáticos
✓ webapp_static/checkout.html   - Interface (modificado)
✓ webapp.py                     - API (modificado)
✓ admin_painel.py              - Admin (modificado)
✓ docs/sistema_cupoms.md       - Documentação completa
✓ IMPLEMENTACAO_CUPONS.md      - Detalhes técnicos
```

---

## 🔧 Funcionalidades

| Recurso | Status | Notas |
|---------|--------|-------|
| Criar cupom | ✅ | Via painel ou API |
| Validar cupom | ✅ | Automático no checkout |
| Aplicar desconto | ✅ | Reduz valor do Pix |
| Listar cupons | ✅ | Via admin |
| Desativar cupom | ✅ | Sem deletar dados |
| Limite de usos | ✅ | Padrão: 1 por cliente |
| Expiração | ✅ | Padrão: 30 dias |

---

## 💡 Exemplos

### Cupom Simples (R$ fixo)
```
Código: DESCONTO20
Valor: 20.00
→ Cliente ganha R$ 20 de desconto
```

### Cupom com Expiração
```
Código: VERAO2024
Valor: 15.00
Dias válido: 60
→ Expira em 60 dias
```

### Cupom com Limite
```
Código: FRETEGRATIS
Valor: 5.00
Usos: 100
→ Pode usar 100 vezes (depois expira)
```

---

## 📊 Banco de Dados

Localização: `database/coupons.db`

Tabelas:
- `coupons` - Cupons cadastrados
- `coupon_usage` - Histórico de uso

---

## 🧪 Testar Localmente

```bash
python test_coupons.py
```

Output esperado:
```
✓ Cupom criado com sucesso
✓ Cupom válido aceito
✓ Cupom inválido rejeitado
✓ Cupom aplicado com sucesso
✓ Cupom percentual criado
✅ Todos os testes de cupom passaram!
```

---

## 🔐 Segurança

✅ Implementado:
- Validação de token checkout
- Verificação de expiração
- Limite de reutilização
- Registro de cada uso
- Código case-insensitive (MAIÚSCULAS)

---

## 📞 Dúvidas Frequentes

**P: Onde vejo meus cupons?**
R: Painel → Cupons → Listar

**P: Como desativar um cupom?**
R: Painel → Cupons → Remover (digita o código)

**P: Posso criar cupom percentual (%)?**
R: Sim, banco suporta. Breve no painel.

**P: O cupom aparece no Pix?**
R: Sim, diminui o valor do QR Code automaticamente.

**P: Preciso reiniciar o bot?**
R: Não, sistema funciona ao vivo.

---

## 🎯 Próximas Sugestões

1. **Integrar com eventos:**
   - Quando ganha cupom no Natal, cria automático

2. **Cupom percentual no painel:**
   - Desconto em % em vez de valor fixo

3. **Cupom por cliente:**
   - Personalizado (ex: PAULO_DESCONTO10)

4. **Relatório de cupons:**
   - Quantos foram usados, economia total

---

## ✨ Pronto para Produção

Seu sistema está **100% funcional** e pronto para usar!

Teste agora criando um cupom no painel de admin.

**Suporte e dúvidas:** Veja `IMPLEMENTACAO_CUPONS.md` para detalhes técnicos.

---

**Sistema instalado e testado com sucesso** ✅

Aproveite! 🎉
