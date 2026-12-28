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

A repetição apresenta outra prévia com os IDs de `retry_ids`, que devem
acompanhar também a nova confirmação. Um conflito `profile_changed` preserva
o perfil atual e sai da repetição. Para mudar esse plano, inicie uma nova
operação explícita. Uma gravação local com falha de sincronização de telas
continua sujeita à rotina de reconciliação do StreamLimiter.

Se o servidor de mídia confirmou os acessos e a gravação local falhou
(`local_pending`), reabra as bibliotecas da conta, confira a seleção e os
downloads e salve sem alterar os valores. O painel relê o servidor sob a
trava e pode atualizar só a cópia local. Se o POST pode ter ocorrido
(`remote_unknown`), verifique primeiro os acessos efetivos no servidor.
O painel não desfaz uma escrita remota nem repete envios incertos.
A abertura do modal e a página Minha Conta são somente leitura.

## Operação e limites

- O cache de exibição do diretório dura 20 segundos. Leituras simultâneas
  compartilham o resultado íntegro. Só quem consultou a origem reconcilia
  perfis. A atualização forçada aceita outra leitura concluída durante a
  espera, apenas para exibição. Os workers precisam compartilhar o mesmo
  volume de configuração, cache e travas.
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
