# Promoções automáticas

O painel administrativo pode ativar ou pausar mensagens promocionais ocasionais,
editar seu texto e ajustar intervalos, teto diário, horário e descanso de cada
cliente. A configuração começa desligada e fica em
`settings/promocoes_automaticas.json`. O texto é simples; `{nome}` é substituído
pelo nome ou username local do cliente. HTML digitado aparece como texto.
Se muitas repetições de `{nome}` ultrapassariam o tamanho de uma mensagem, o
nome é abreviado nas substituições para manter o texto dentro de 4000 unidades
UTF-16. O texto fixo da promoção é preservado.

Os padrões são uma tentativa a cada 30 a 90 minutos, até 20 por dia, entre 9h e
20h de Brasília, com pelo menos 72 horas entre promoções para a mesma pessoa.
O horário final é exclusivo. O painel permite pelo menos 15 minutos entre
tentativas, 24 horas entre mensagens à mesma pessoa e no máximo 100 tentativas
por dia. O sorteio escolhe um cliente elegível por vez, não uma transmissão em
massa. Ativar agenda o primeiro envio; não envia imediatamente.
Alterar os intervalos ou horários reagenda a partir daquele momento, respeitando
também qualquer espera imposta pelo Telegram. Editar só o texto mantém a agenda.

Só arquivos locais válidos de clientes com ID Telegram positivo são elegíveis.
Banidos, bloqueados e quem optou por sair não recebem. Cada mensagem contém
**Parar promoções**. O cliente também pode usar `/pararpromocoes` ou
`/receberpromocoes` no privado do bot. A preferência é independente de avisos
transacionais de compra e pagamento.

Agenda, tentativas, descanso e preferências ficam em
`database/promocoes_automaticas.db`. A reserva acontece antes da chamada ao
Telegram. Reiniciar não gera transmissão acumulada, e duas instâncias não
reservam o mesmo horário simultaneamente. Falhas também consomem o intervalo e
o teto diário; isso prioriza evitar repetições. Uma falha de processo entre
reserva e envio pode perder aquela tentativa, sem reenviá-la automaticamente.

Respostas 429 respeitam `retry_after`; bloqueios 403 e destinatários inexistentes
ficam excluídos. Desativar interrompe os próximos envios, mas uma chamada já em
andamento pode terminar. A frequência de outros módulos de comunicação da loja
não é contabilizada por este recurso. Os testes simulam Telegram e relógio;
nenhuma mensagem real precisa ser enviada para validá-lo.
