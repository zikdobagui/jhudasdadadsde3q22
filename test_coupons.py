# -*- coding: utf-8 -*-
"""Testes para o sistema de cupons."""
import coupons
import os
import time

# Limpar banco anterior para testes
if os.path.exists(coupons.ARQ):
    os.remove(coupons.ARQ)

def test_criar_cupom():
    """Testa criação de cupom."""
    resultado = coupons.criar_cupom(
        codigo='TESTE10',
        valor_desconto=10.00,
        descricao='Cupom de teste',
        dias_validade=30
    )
    assert resultado['ok']
    print("✓ Cupom criado com sucesso")

def test_validar_cupom_valido():
    """Testa validação de cupom válido."""
    coupons.criar_cupom('DESCONTO20', 20.00, 'Desconto de 20 reais')
    resultado = coupons.validar_cupom('DESCONTO20', 123)
    assert resultado['valido']
    assert resultado['desconto'] == 20.00
    print("✓ Cupom válido aceito")

def test_validar_cupom_invalido():
    """Testa cupom inválido."""
    resultado = coupons.validar_cupom('INEXISTENTE', 123)
    assert not resultado['valido']
    print("✓ Cupom inválido rejeitado")

def test_aplicar_cupom():
    """Testa aplicação de cupom."""
    coupons.criar_cupom('CUPOM50', 50.00, 'Cupom de 50', usos_maximos=1)
    desconto = coupons.aplicar_cupom('CUPOM50', 123, 100.00, 'checkout_token_123')
    assert desconto == 50.00
    print("✓ Cupom aplicado com sucesso")

def test_cupom_percentual():
    """Testa cupom com desconto percentual."""
    coupons.criar_cupom(
        'PERCENT10',
        10,
        'Desconto de 10%',
        desconto_percentual=True,
        valor_maximo=50.00
    )
    resultado = coupons.validar_cupom('PERCENT10', 456)
    assert resultado['desconto'] == 10
    assert resultado['desconto_percentual'] == 1
    print("✓ Cupom percentual criado")

if __name__ == '__main__':
    test_criar_cupom()
    test_validar_cupom_valido()
    test_validar_cupom_invalido()
    test_aplicar_cupom()
    test_cupom_percentual()
    print("\n✅ Todos os testes de cupom passaram!")
