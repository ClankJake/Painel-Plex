# Conciliação e recuperação de pagamentos

O agendador consulta até oito cobranças por lote a cada cinco minutos, em
ordem de identificador. A varredura inclui Efí, Mercado Pago, Gates2b e BPIX.
Mantenha o banco com a tabela `tasks` nos backups e restaure-o junto com os
perfis e os recibos. As pendências usam a estrutura existente.

## Decidir se falta uma renovação

- `ATIVA` pode receber confirmação tardia com valor validado. A transição
  condicional para `PROCESSANDO` e a tarefa `pix` são gravadas juntas.
- `PROCESSANDO` com tarefa `pix` significa pagamento confirmado com aplicação
  pendente. O agendador retoma a tarefa. A conclusão local e a alteração
  do perfil pertencem à mesma transação.
- Um registro antigo em `FALHOU`, `EXPIRADA`, `CANCELADA` ou `PROCESSANDO`
  sem tarefa recuperável pode ter alterado o vencimento antes de falhar.
  Se o gateway confirmar o recebimento, `pix_revisao` registra essa informação
  uma vez e mantém o estado original. O resumo financeiro administrativo
  (`GET /api/payments/financial/summary`) indica `confirmed_for_review`
  em `pending_review`. A consulta lista até 100 casos, priorizando confirmações.
- Cobranças concluídas, revertidas ou excluídas ficam fora da varredura.

Antes de ajustar um caso legado, compare o identificador, valor e estornos
no extrato com o histórico de pagamentos, o vencimento e o limite de telas
da conta. Registre a decisão na auditoria da operação. Corrija manualmente
apenas o benefício comprovadamente faltante. Não reabra o recibo por SQL
nem repita o webhook para forçar uma renovação. Se o gateway descontinuou
a consulta histórica, será necessário obter o comprovante diretamente com ele.

## Pendências depois da confirmação

A cada minuto o agendador tenta novamente a sincronização de telas, os
créditos de indicação e a rotação do token que ficaram pendentes. A tarefa
de telas usa o limite atual. No Jellyfin, a ausência confirmada do plugin
mantém o controle local. Uma falha ao consultar ou gravar o limite permite
nova tentativa. A rotação aguarda o aceite de um convite pendente e preserva
um link já substituído. A recuperação de um efeito não renova a assinatura.

O Seerr tem fila independente. Bloquear uma conta suspende uma importação
pendente. Revogar a permissão cancela a importação. Se a chamada já estava
em curso, o painel tenta remover o acesso e guarda a remoção para repetir
em caso de falha. Uma indisponibilidade do Seerr pode atrasar a remoção
remota. As APIs externas podem receber chamadas repetidas após uma queda.

## FileLock e múltiplos containers

`FileLock` coordena processos que veem os mesmos arquivos em
`CONFIG_DIR/locks`. Use uma réplica com um agendador ativo. Se houver
vários containers, todos precisam montar o mesmo volume de travas e o
sistema de arquivos precisa garantir travas consultivas entre os processos.
Caminhos iguais em volumes independentes ou apenas um banco compartilhado
não garantem exclusão mútua. Não apague os arquivos com o painel em execução.

Em vários hosts, verifique a semântica de bloqueio do volume. Se ela não
for garantida, mantenha uma réplica até implementar coordenação distribuída.
As transações protegem o estado local, mas não serializam chamadas remotas
de processos com travas independentes.
