import httpx
import json
import random

timeout = httpx.Timeout(40, pool=None)

hc = httpx.Client(http2=True, timeout=timeout)

virtualPayToken = "token virtualpay caso queira integrar futuramente"


def pagador_configurado():
    """Nome e CPF do pagador definidos pelo dono da loja (painel do Bot Pai), ou None."""
    try:
        with open('settings/credenciais.json', 'r', encoding='utf-8-sig') as arquivo:
            pagador = json.load(arquivo).get('pagador_fixo') or {}
    except Exception:
        return None
    nome, cpf = str(pagador.get('nome') or '').strip(), str(pagador.get('cpf') or '').strip()
    return (cpf, nome) if nome and len(cpf) == 11 and cpf.isdigit() else None


def datauser():
    fixo = pagador_configurado()
    if fixo:
        cpf, nome = fixo
        yield cpf, nome, ''.join(c for c in nome if c.isalnum()).lower() + '@gmail.com'
        return
    with open('pessoas.json', 'r', encoding='utf-8') as arquivo:
        data = json.load(arquivo)   
    if "pessoa" in data:
        pessoas = data["pessoa"]
        random.shuffle(pessoas)
        for pessoa in pessoas:
            cpf, nome = pessoa["cpf"], pessoa["nome"]
            sobrenome = nome.split()[-1] if nome.split() else nome
            nome_usuario = ''.join(c for c in nome if c.isalnum()).lower()
            email = f"{nome_usuario}@gmail.com"
            yield cpf, nome, email
