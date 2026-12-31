# Conciliação e recuperação de pagamentos

O agendador consulta até oito cobranças por lote a cada cinco minutos. Quando
há fila nas duas categorias, até seis vagas são para cobranças ativas e pelo
menos duas são para retornos tardios. Cada fila avança por identificador.
A varredura inclui Efí, Mercado Pago, Gates2b e BPIX.
Mantenha o banco com a tabela `tasks` nos backups e restaure-o junto com os
perfis e os recibos. As pendências usam a estrutura existente.

## Atualização de instalações existentes

Faça backup do volume de configuração e do banco antes de atualizar. A imagem
Docker já executa `flask db upgrade` no início. Em instalações manuais, execute
esse comando na nova versão antes de iniciar o servidor e recompile os recursos
com `npm ci` e `npm run build`. A revisão `d3b2174fa900` sucede `c50ae81f94d2`.
Ela acrescenta colunas opcionais à tabela `pix_payments`, índices únicos para
a operação e o pedido e os estados `EXPIRADA` e `CANCELADA`. Não exige alteração
dos preços, planos, credenciais ou endereços de webhook.

O downgrade recusa estados que a versão anterior não representa e operações
novas em aberto. Evite restaurar um backup anterior a uma cobrança recebida
sem antes conciliar as transações posteriores. O backup também pode conter
códigos PIX ainda válidos e deve ter acesso restrito.

## Retomar um pagamento

Na Minha Conta, abra Pagamentos. No portal, retorne pelo mesmo link válido.
Quando houver um PIX disponível, confira o plano e o valor antes de continuar.
O servidor consulta o provedor antes de reapresentar o código. Se a confirmação
já chegou, acompanhe a aplicação e, quando necessário, confirme a conta Plex.
A validade só aparece quando há uma data de expiração com fuso confiável.

O link público permite apenas a renovação das telas contratadas. O adicional
temporário de XP altera o limite de uso. Para trocar de plano ou acompanhar um
upgrade proporcional, entre na Minha Conta. O pagamento concluído pode invalidar
o link original. Se isso ocorrer, consulte a assinatura e o histórico na conta.

## Conferir uma tentativa de emissão sem resposta

A reserva local é gravada antes da requisição ao banco. O mesmo identificador
serve de txid na Efí e de referência externa nos outros dois provedores. O
Mercado Pago aceita a busca pela referência e a Gates2b pode informar o vínculo
no webhook assinado. Para a Gates2b, sem o id remoto e sem um retorno assinado
com a referência externa, é preciso conferir a tentativa no provedor.

Não oriente o assinante a repetir o pagamento se a emissão ficou incerta.
Uma falha de rede, a falta do QR e o fim do contador não comprovam a baixa
bancária. Uma reserva nova mantém o crédito e a vaga de cupom até a baixa ou
confirmação. Para cobranças anteriores à atualização, o código pode não estar
disponível e as janelas de reserva antigas continuam valendo.

A tarefa `pix_divergencia` identifica um retorno com valor ou moeda incompatível.
O resumo financeiro administrativo sinaliza `amount_mismatch` em `pending_review`.
Essa divergência, por si só, não confirma o pagamento. Compare com o extrato antes
de qualquer ajuste. Um novo retorno válido da cobrança ativa pode concluir a
conciliação. Não divulgue códigos, tokens ou links de pagamento no suporte.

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
