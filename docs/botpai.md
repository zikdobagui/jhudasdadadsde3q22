# Bot Pai: licenças e bots filhos

O site/API roda no processo principal já existente. O `start.py` também inicia
automaticamente um gerenciador local, permitindo hospedar filhos na própria
Square Cloud. Em `settings/botpai.json`, `hospedar_local: true` ativa esse modo e
`max_filhos: 1` limita a um filho por padrão. A memória real precisa comportar o
principal e o filho; o limite não representa garantia de capacidade do plano.
Bots além do limite ficam em **Aguardando ativação** no painel ADM, aba Bot Pai /
Keys, onde o ADM ativa (abre mais uma vaga) ou desliga cada bot.
Publique também esse arquivo e reinicie a aplicação principal, não só o filho.

No log deve aparecer `[BOTPAI] Gerenciador local iniciado`. O gerenciador usa a
API interna em `127.0.0.1`, na mesma porta do site, e cria a autenticação local
automaticamente. Para esse modo, não é necessário criar `gerenciador.json` nem
deixar o PC ligado. Para usar somente outra máquina, desative `hospedar_local`.

O painel distingue pedido de ligar, processo iniciado e conexão confirmada com
o Telegram. “Conectado” exige uma consulta `getUpdates` bem-sucedida; enviar uma
mensagem de cadastro ou abrir um processo Python não basta. Falhas de token,
conflito e conexão são exibidas sem expor segredos. Um webhook anterior é removido
quando o filho inicia o polling.

## Gerenciador externo opcional (PC ou outro servidor)

1. Atualize os arquivos do projeto na Square Cloud e reinicie `start.py`.
2. No privado do bot principal, como dono, envie `/botpai`. O mesmo painel está
   no botão **Bot Pai · Alugar Bots** do painel administrativo no Telegram.
3. O comando do dono mostra a `runner_key` e o exemplo de configuração. Essa
   chave é exclusiva da sua hospedagem e não deve ser entregue aos clientes.
4. Na máquina que vai hospedar, copie `bot_pai/gerenciador.example.json` para
   `bot_pai/gerenciador.json` e preencha `api_url` e `runner_key`.
5. Com Python e as dependências do projeto instalados, execute:

```powershell
python bot_pai/gerenciador.py
```

A primeira execução salva um `runner_id` exclusivo. Mantenha esse arquivo e o
gerenciador abertos para os bots continuarem disponíveis. Ctrl+C encerra os
filhos dessa execução. Não copie o mesmo `runner_id` para outra máquina.

O gerenciador externo não foi instalado como serviço de inicialização do Windows.
A memória disponível deve ser
medida conforme a quantidade de filhos e o uso real; não existe limite fixo de
bots garantido pelo código.

## Gerar e entregar licenças

No painel administrativo web (`/admin`), abra **Bot Pai / Keys**. Escolha prazo
e quantidade e clique em **Gerar keys**. A janela de resultado permite copiar
as keys; a lista mostra disponíveis, usadas e canceladas. Só keys livres podem
ser canceladas. A aba também lista os bots licenciados, sem expor seus tokens.

No painel Telegram, abra **Bot Pai · Alugar Bots** e use os botões de 1 dia,
7 dias ou 1 mês. **Prazo / quantidade** permite valores como `15d 3`.
**Ver keys** mostra a lista. Os comandos abaixo também continuam disponíveis.

Somente administradores no privado do bot principal podem usar:

| Comando | Função |
| --- | --- |
| `/gerarkey 1d` | Uma key de 1 dia |
| `/gerarkey 1m 5` | Cinco keys de 30 dias |
| `/keys` | Últimas keys e estado de uso |
| `/revogarkey KEY-...` | Cancelar uma key ainda livre |
| `/botsfilhos` | IDs, donos, licenças e estado dos processos |
| `/estenderbot BF-XXXXXXXX 7d` | Acrescentar tempo ao mesmo bot |
| `/botpai` | Ajuda; somente o dono recebe a chave mestre do gerenciador |

Unidades aceitas: `h`, `d`, `m` (30 dias) e `a` (365 dias). O prazo começa no
resgate, não na geração. Uma key pode ser usada uma única vez, para cadastro ou
renovação. O banco de licenças é `database/botpai.db`: faça backup privado dele.

## Fluxo do cliente

1. Abrir `/botpai`. Não precisa fazer login para cadastrar o novo bot.
2. Ter uma key válida e o token do próprio bot criado no BotFather.
3. Informar key, nome da loja, ID do dono no Telegram, token do próprio bot e
   estoque próprio ou central. O servidor valida o token pelo `getMe`.
4. Guardar o link privado e o ID `BF-XXXXXXXX`. O fragmento do link contém a
   chave do painel; não aparece na URL recebida pelo servidor em um GET.
5. Configurar nome, suporte, imagem opcional, admins, canais de logs/vendas,
   pagamentos e margem do estoque central. O painel aceita Mercado Pago,
   PushinPay, MisticPay, VirtualPay e NexGet, com seleção do gateway ativo,
   PIX automático/manual, limites e bônus. Campos de pagamento vazios no
   formulário mantêm a configuração existente; os segredos não voltam ao navegador.
6. Usar ligar/desligar/reiniciar. São comandos para o gerenciador, não confirmação
   instantânea de conectividade com o Telegram. O painel mostra o estado do processo.
7. Renovar com outra key no mesmo painel. Os dados locais são mantidos.

O ID do dono pode ser corrigido pelo painel; a troca desfaz o vínculo anterior
e invalida códigos pendentes. Cadastrar sem login não autoriza débitos na loja
principal. Para usar o estoque central, use **Enviar código no Telegram** e
confirme o código recebido pelo dono. O código vale por 10 minutos e permite
até cinco tentativas. O dono precisa ter iniciado uma conversa com o bot filho
ou principal para receber a mensagem. Também é possível vincular pela sessão
da loja principal: a conta autenticada deve corresponder ao ID informado. No estoque
próprio, esse vínculo é opcional. Contas só de e-mail não verificam posse de um
Telegram. Cadastros anteriores já verificados são preservados na migração.
Isso impede configurar o saldo de outra pessoa como fonte de compras centrais.
O bot principal e o mesmo bot com um token rotacionado não podem ser cadastrados
como outro filho. Não há validação de posse do BotFather além da posse do token.

## Runtime limpo e estoque

Cada bot usa `bot_pai/runtime/licenciados/BF-XXXXXXXX/`. O gerenciador copia apenas
dependências Python locais, cria textos neutros e usa o modelo público de
credenciais. Não copia bancos, clientes, saldos, imagens, backups, histórico,
estoque ou credenciais reais do principal. IDs antigos de administrador são
substituídos. O `/start` usa o nome configurado pelo cliente e não exige seu grupo
reserva. O site da loja principal não é iniciado por cada filho nem disputa a
porta do PC. O motor de loja/administrador do Telegram é reaproveitado.

No estoque próprio, o filho começa vazio; o cliente cadastra produtos no `/admin`
do próprio bot. No central, a API reconhece o segredo daquele filho e cobra do
saldo do dono vinculado, usando a reserva de estoque já existente. O dono precisa
ter cadastro e saldo no principal. A chave mestre do estoque não é distribuída.

As credenciais de pagamento começam vazias. Outras integrações opcionais não são
copiadas do principal e precisam de configuração própria, quando usadas. Um bot
filho não ganha automaticamente uma loja web com domínio próprio.

## Cliente hospedando em outro lugar

Gere um pacote sem dados privados:

```powershell
python bot_pai/gerenciador.py --exportar bot-filho-limpo.zip
```

Entregue o ZIP ao cliente. No painel, ele baixa a configuração individual. Na
outra máquina, extrai o pacote, instala as dependências e executa:

```powershell
python -m pip install -r requirements.txt
python bot_pai/gerenciador.py --config BF-XXXXXXXX-cliente.json
```

A configuração individual só permite consultar aquele bot. Antes de iniciar,
selecione **Minha máquina / outro servidor** no campo de hospedagem do painel e
salve. O gerenciador da equipe deixa de buscar esse bot. O cliente não recebe
a `runner_key`. A API mantém uma concessão de execução de 90 segundos por bot,
renovada pelo gerenciador a cada ciclo de 15 segundos. Para transferir, pare o
gerenciador anterior e aguarde a concessão expirar antes de iniciar o novo.

Configuração, licença e estoque central vêm da API. Clientes, saldos, estoque
próprio e histórico de cada filho ficam no runtime da máquina que o executa.
Para trocar de máquina sem perder esses dados, transfira um backup privado da
pasta do mesmo ID, com os processos parados. Não há sincronização automática
dessas bases entre hosts. O `runner_id` continua exclusivo de cada host.

## Vencimento e indisponibilidade

O bootstrap valida a licença antes de iniciar o motor e a revalida até a cada
20 segundos. O gerenciador também confirma o estado a cada ciclo. Vencimento,
desligamento e perda da concessão interrompem a execução na hora. Uma falha curta
de comunicação (servidor lento ou reiniciando) não derruba o bot: o gerenciador
tolera até 60 segundos e o filho segue só até o fim da concessão já confirmada (no
máximo 90 segundos). Os dados não são apagados por uma falha de rede. O relógio do
servidor define o prazo. O bot não continua operando offline por tempo indeterminado.

Após vencer, os dados ficam por 30 dias. Ao receber a ordem após esse prazo, o
gerenciador exclui somente a pasta validada daquele ID. O servidor primeiro
marca o cadastro como removido para não aceitar uma renovação durante a exclusão.
Sem gerenciador/PC ligado, a remoção local só pode ocorrer quando ele voltar.
Depois da remoção, uma nova ativação exige outra key e um novo cadastro.

Este é controle operacional de instalações gerenciadas. Código Python entregue
ao cliente pode ser alterado; a licença não é uma proteção inviolável contra
alguém modificar a cópia do motor fora do gerenciador.

## Emojis premium globais

O envio passa por `emojis_transporte.py` antes da chamada HTTP ao Telegram,
incluindo texto puro, HTML, Markdown, legendas, álbuns, edições e conteúdo inline.
O módulo reconhece sequências Unicode completas (bandeiras, tons de pele e emojis
combinados), preserva entidades UTF-16, links e conteúdo de `code`/`pre`.
Cada botão recebe um único `icon_custom_emoji_id`; emojis decorativos saem do
rótulo para evitar a duplicação com a versão estática.

O catálogo fica em `database/emojis_premium.json`. Os emojis enviados por admins
com `/emojiid` passam a valer globalmente. Os pacotes conhecidos são consultados
em segundo plano e somente suas variantes animadas ou em vídeo são importadas.
Quando não há equivalente cadastrado, o bot usa o ícone premium padrão da estrela,
cujo desenho pode diferir do emoji original. O gerenciador distribui somente os
mapas de IDs aos filhos e preserva as escolhas locais deles.

Instale as dependências de `requirements.txt` e reinicie a aplicação principal
para atualizar também os filhos gerenciados. A renderização exige as permissões
do Telegram para custom emojis (dono Premium nos chats permitidos ou usuário
adicional comprado no Fragment). Alertas de callback não aceitam custom emojis;
notificações do sistema podem mostrar o emoji comum, e a reprodução da animação
depende do arquivo e das configurações do aplicativo do destinatário.

## Validação

```powershell
python -m unittest test_emojis_globais test_botpai test_revenda test_comissao_modos test_webapp_global test_reserve_access test_catalog_message test_api_notifications -q
```

Os testes usam banco temporário, tokens fictícios, Telegram simulado e um teste
HTTP local entre API e gerenciador. O motor real também é iniciado em runtime
vazio com a rede bloqueada e o polling substituído. A interface foi exercitada
em 1440×900 e 390×844 com respostas simuladas; capturas em `artifacts/botpai/`.
Não foi feito provisionamento de cliente real nem ativação na Square Cloud.
