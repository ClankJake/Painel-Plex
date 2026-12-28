# Administração de usuários

## Confirmação das operações em massa

Os POSTs `/api/users/update-all-limits` e `/api/users/update-all-libraries`
requerem sessão de administrador e duas etapas. Não há cliente de produção no
repositório que precise do antigo envio direto. Integrações próprias que
usavam essa forma devem adotar a prévia antes de atualizar o painel.

1. Envie o valor com `preview: true`. Para telas use um inteiro de 0 a 6.
   Zero e o valor legado -1 removem o limite próprio. Para bibliotecas envie
   uma lista de títulos válidos, sem alterar downloads. Confira os elegíveis,
   ignorados e, na remoção, o padrão do StreamLimiter.
2. Após a confirmação humana, envie o mesmo valor com o `scope` recebido,
   sem `preview`. A referência opaca é de uso único e vale por até três
   minutos. O cache de arquivos pode descartá-la antes. Em HTTP 409, obtenha
   outra prévia e peça outra confirmação. Não reenvie no automático.

A verificação considera o servidor e sua configuração, o administrador, a
operação, os valores, os IDs elegíveis e a seleção de repetição. Uma mudança
do padrão detectada entre a prévia e a remoção global também exige nova prévia.
Os filtros da página não restringem o lote inicial.

O servidor guarda uma assinatura dos campos relevantes de cada perfil.
Limites dependem de telas e datas da assinatura e do teste. Bibliotecas
dependem dos acessos e da permissão de download. Ambos consideram o servidor,
o estado, a reativação e o convite pendente. Na execução, cada tarefa adquire
a trava de acesso da conta, abre uma leitura atual no banco e mantém a trava
até o fim da alteração. Os caminhos de renovação e pagamento já usam essa
trava. Nenhum valor de perfil enviado pelo navegador serve de versão.

## Leitura do resultado

O HTTP 200 de um lote indica que o relatório está disponível. Confira
`success`, `partial` e `issues`. Cada pessoa tem um único desfecho.

- `total = updated + skipped + conflicts + failed + pending + not_started`.
- `eligible` é o número selecionado antes da execução. `skipped` inclui
  inelegíveis iniciais e pessoas que perderam a elegibilidade sob a trava.
- `processed` conta quem chegou à verificação individual, incluindo conflitos,
  sem contar os ignorados, os ocupados nem os itens sem tempo para iniciar.
- `busy` está em `failed`. `unknown` está em `pending`. `plugin_absent` está
  em `updated`. Não some esses indicadores aos desfechos.
- `duration_ms` cobre também a consulta do diretório e do catálogo. A auditoria
  registra contagens e motivos, sem o conteúdo dos perfis.

## Repetir falhas sem sobrescrever pagamentos

O relatório oferece repetição quando há falhas recuperáveis e o servidor
conseguiu guardar a referência. Para repetir, envie os mesmos valores,
`retry_ids` e `retry_ref` do resultado tanto na prévia quanto na confirmação.
A lista de IDs precisa coincidir com a seleção do servidor, sem duplicatas.
Os IDs sozinhos não autorizam uma repetição.

A referência é opaca e fica no cache por até dez minutos. Ela vincula o
administrador, o servidor, a operação e os valores às versões dos perfis da
primeira prévia. Uma nova tentativa que também falhe recebe outra referência
com as mesmas versões para as falhas restantes. O painel nunca usa o plano
recém-pago como base para reaplicar uma solicitação antiga.

A prévia informa `original_failed` (itens recebidos para esta tentativa),
`eligible`, `excluded`, `skipped`, `conflicts` e os conflitos em `issues`.
Uma alteração relevante gera `profile_changed`. A pessoa fica fora da
repetição, inclusive se a mudança ocorrer entre essa prévia e a escrita.
O painel confere as versões novamente sob a trava de acesso. Por exemplo,
se o lote de duas telas falhou e o usuário comprou quatro, a repetição
preserva as quatro telas e o recibo. Uma mudança apenas nas permissões de
download não bloqueia uma edição de telas.

A execução consome a referência sob a trava administrativa, mesmo quando
duas abas receberam prévias. Se ninguém continuar elegível, a prévia encerra
a tentativa sem emitir `scope`. O relatório original fica disponível no modal.
Uma referência inválida, ausente, expirada ou consumida resulta em HTTP 409
com `invalid_retry`. Para alterar os planos atuais de propósito, inicie uma
operação independente, sem os dois campos de repetição, e confirme uma nova
prévia. Nunca remova os campos automaticamente para contornar o conflito.

## Alterações individuais

- Para editar telas, leia `GET /api/users/profile/<id>?limit_policy=true`.
  Apresente o limite de `profile`. Em `POST /api/users/update-limit`, envie
  `limit_version` como `version` para limites positivos. Para remover o limite
  próprio, use `screens: 0` e envie `removal_version` como `version`.
  No Jellyfin, a confirmação usa a política atual de `stream_policy`.
  Se o padrão for desconhecido, informe a incerteza. Se o plugin ou o
  padrão mudar até a verificação sob a trava, recarregue e confirme de novo.
  No Plex, as duas versões de telas coincidem.
- Leia `GET /api/users/libraries/<id>`. Envie o campo `version` dessa resposta
  em `POST /api/users/update-libraries`, inclusive ao alterar apenas downloads
  ou usar `reconcile: true`. Uma leitura parcial ou de contingência não
  autoriza a edição.

A assinatura considera a conta, o administrador, o servidor e os campos da
operação. Para bibliotecas inclui também a seleção remota e os downloads.
O painel relê o perfil sob a trava e confere os acessos remotos antes de
gravar. Dados divergentes ou versão ausente geram HTTP 409 com
`profile_changed`. A edição permanece visível com o envio desabilitado.
**Recarregar dados** substitui a edição pelos valores atuais. Confira-os
antes de salvar novamente. Uma falha temporária ao conferir os acessos
impede a gravação. Se outra atualização ocupa a trava, aguarde e tente de novo.

Se o servidor de mídia confirmou os acessos e a gravação local falhou
(`local_pending`), reabra as bibliotecas da conta, confira a seleção e os
downloads e salve sem alterar os valores. O painel relê o servidor sob a
trava e pode atualizar só a cópia local. Se o POST pode ter ocorrido
(`remote_unknown`), verifique primeiro os acessos efetivos no servidor.
O painel não desfaz uma escrita remota nem repete envios incertos.
A abertura do modal e a página Minha Conta são somente leitura.

## Renovação manual e edição do vencimento

Leia `GET /api/users/profile/<id>` ao abrir o perfil. Guarde as referências
em memória apenas enquanto estiver editando. A ação rápida também recebe
`renewal_version` na listagem. As versões são específicas do administrador,
da conta, do servidor e da operação. Consideram vencimento, dia de cobrança,
teste, tarefas, telas, situação da conta, reativação e convite pendente.

Para renovar, envie `POST /api/users/renew/<id>` com `version` igual a
`renewal_version`, `months` positivo e uma das bases abaixo.

| `base` | Referência usada pelo servidor |
| --- | --- |
| `expiry_date` | Vencimento atual do banco ou agora, o que ocorrer por último. É a ação rápida de um mês. |
| `today` | Hoje, observando a âncora de faturamento existente. |
| `custom` | Data escolhida explicitamente em `base_date` no formato `AAAA-MM-DD`. Uma data passada usa hoje. |

Envie `base_date` somente com `custom`. Para mudar a hora, use
`expiration_time` quando o horário universal estiver desativado. O cálculo
respeita o fuso configurado e o último dia de cada mês. As opções que
substituem um vencimento futuro exigem confirmação do risco de redução
do período pago e `confirm_replace: true`. Sem ela a API devolve HTTP 409
com `confirm_replace`.

Para editar a data diretamente, use `POST /api/users/profile/<id>` com
`version` igual a `expiration_version` e `expiration_datetime_local` em ISO
com deslocamento local. Use `null` para remover a data. Também confirme
expressamente a substituição ou remoção de um vencimento futuro. Essa
edição não gera receita. Ao salvar contatos, omita a data se ela não mudou.
O Telegram mantém as referências próprias de vínculo.

### Conflito, confirmação e recuperação

A verificação ocorre após adquirir a mesma trava por conta usada na
renovação por pagamento e reler o banco. Com HTTP 409 e `profile_changed`,
o pedido termina antes de alterar a conta, o histórico, as tarefas ou as
notificações. Use **Recarregar dados**, confira o novo vencimento e decida
novamente. Nome, telefone e Discord em edição podem ser recuperados quando
os valores originais ainda coincidem. Por exemplo, se o Pix prorrogou
15/01/2027 até 15/04/2027, a ação de mais um mês após recarregar resulta em
15/05/2027.

O painel prepara a próxima tarefa e confirma vencimento, recibo manual e
notificação interna na mesma transação. Só então remove as tarefas antigas.
Se a gravação falhar, verifica no banco se a tarefa nova foi adotada antes
de cancelá-la. Tarefas atrasadas releem a assinatura sob a trava antes
de bloquear o acesso. Uma renovação concluída muda a versão da assinatura.

- Com `busy`, aguarde a operação em curso e confira os dados atuais.
- Após timeout, perda da resposta ou resultado `unknown`, confira o perfil
  e o histórico financeiro antes de decidir se há algo a fazer. O painel
  não reenvia a renovação automaticamente.
- Com `success: true` e `pending: true`, a renovação foi registrada. Confira
  a restauração do acesso no servidor antes de usar a ação de reativação.
  Não gere um segundo recibo para corrigir acesso ou notificação.

O agendador, a auditoria e os serviços externos não participam da transação
financeira. Após uma interrupção do processo, confira o agendamento e o
acesso. Uma falha de entrega de notificação externa não estorna a renovação.
Os fluxos automáticos de Pix e crédito mantêm suas próprias regras.

## StreamLimiter no Jellyfin

Os cartões e a rotina de sincronização usam a mesma validação da consulta
geral. Um mapa `limits` vazio é válido. Campo ausente, mapa inválido, GUID
inválido ou repetido após normalização e valores que não sejam inteiros
não negativos interrompem a comparação inteira. A rotina registra o motivo
sem o corpo recebido e não envia alterações nessa rodada. O próximo ciclo
pode recuperar a sincronização. Um limite salvo localmente com envio pendente
continua sujeito a essa rotina.

Se somente `defaultMaxStreams` for desconhecido, o painel ainda apresenta
limites individuais confirmados. Onde depender do padrão, o limite efetivo
permanece desconhecido. Apenas a ausência confirmada do plugin indica
controle exclusivo pelo painel.

## Operação e limites

- O cache de exibição do diretório dura 20 segundos. Leituras simultâneas
  aguardam até 20 segundos pela trava daquele servidor. Só a consulta nova
  reconcilia perfis. O diretório é publicado depois que essa etapa termina.
  As outras abas releem o banco e usam o diretório apenas para exibição.
  Uma atualização manual pode aproveitar a publicação ocorrida durante a
  espera. O cache não guarda os cartões montados nem tokens de pagamento.
  Perfis identificados como pertencentes ao outro backend ficam de fora.
  Se a reconciliação falhar, a leitura não é publicada. Se a espera expirar,
  a API devolve HTTP 504 e a página conserva os últimos dados válidos.
  Os workers precisam compartilhar o volume de configuração, cache e travas
  e a mesma chave de assinatura.
- O trabalho é síncrono, com até quatro tarefas e 45 segundos para admitir
  itens, contados desde o início da rota. Os pedidos de escrita usam o
  tempo restante, até oito segundos por espera HTTP no lote. Esse prazo não
  cancela transações ou conexões em andamento. O painel aguarda as tarefas
  antes de devolver o resultado.
- No Nginx Proxy Manager, deixe o tempo de leitura do proxy acima da duração
  observada para o lote, com margem para chamadas já iniciadas e para a
  consulta inicial. Se a conexão cair, confira a auditoria e os acessos
  atuais antes de iniciar outro lote. Um processo interrompido pode não
  concluir a auditoria. Para retomar automaticamente um lote seria necessário
  registrar o progresso de cada item de forma durável.
- O painel não controla alterações feitas diretamente no Plex ou Jellyfin
  por programas externos. A comparação protege os campos observáveis no
  painel. Não detecta mudanças intermediárias que retornem ao valor original.
