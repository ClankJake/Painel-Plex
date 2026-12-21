# Conquistas

A página de estatísticas e os perfis consultam as medalhas salvas. O filtro de dias só muda os indicadores visuais. Abrir um perfil também deixou de agendar a sincronização do XP. O nível mostrado usa o saldo vitalício confirmado.

## Central de conquistas

Abra **Estatísticas → Central de conquistas**. O resumo conta medalhas distintas nas categorias ativas. Cada cartão representa uma categoria. O total disponível inclui todas as metas dessas categorias. A conclusão divide as medalhas já obtidas pelas elegíveis, excluindo metas ainda inacessíveis, como as de uma temporada ausente. Uma falha temporária mantém o denominador e o último progresso válido da janela. A central sinaliza a falha e separa as metas temporariamente indisponíveis das bloqueadas. Categorias desativadas saem do catálogo ativo. Uma recorrência pode somar XP novamente sem aumentar a quantidade de medalhas distintas. O XP recebido soma os lançamentos de conquista do extrato, inclusive de categorias posteriormente desativadas.

A barra mede o avanço na janela atual. Se você conquistou Ouro com uma meta de 20 filmes e ela passou a 30, assistir a 22 filmes mostra 73%. O Ouro fica na coleção. Quando todas as medalhas do ciclo já foram conquistadas, a nova meta é informativa e não gera outro prêmio. Toque no cartão ou use Enter para consultar critérios, datas e valores. Escape fecha os detalhes e devolve o foco.

**Já conquistadas** considera qualquer medalha válida, inclusive de ciclos anteriores. **Bloqueadas no período atual** reúne categorias disponíveis sem medalha nem progresso no período correspondente. **Em progresso** requer atividade e uma meta alcançável. **Concluídas no período** considera a coleção permanente ou o ciclo recorrente atual. **Temporariamente indisponíveis** aparece quando necessário. **Mais recentes** ordena pela última conquista válida e **Mais raras** inclui apenas medalhas classificadas. A seleção permanece ao atualizar a central ou recarregar a página. A ordem padrão prioriza os últimos sete dias, a proximidade da meta e a medalha mais alta.

Em uma categoria recorrente, o cartão separa a medalha do período atual do melhor resultado histórico. Ao renovar o período, o progresso volta a acompanhar a nova janela. A central conta uma vez cada combinação de categoria e medalha. O total de ocorrências válidas mostra as repetições, incluindo os níveis inferiores recebidos no mesmo desbloqueio.

Os detalhes mostram a data, o período, a meta salva, o resultado, a meta atual e o prêmio por ocorrência. O histórico pessoal carrega dez registros por página. Uma revogação retira a ocorrência da contagem válida e conserva o XP já pago. Se faltarem os critérios originais ou o motivo de um limite antigo, o painel indica a ausência. O extrato distingue crédito integral, parcial ou zero e registra o teto de XP, o de bônus ou ambos quando aplicáveis.

A central é pessoal. O perfil público respeita a privacidade do ranking e a configuração de exibição pública. Cada categoria pública mostra apenas a maior medalha válida. Expanda a descrição com clique, toque, Enter ou Espaço. Apenas o titular e administradores têm acesso aos critérios registrados e ao progresso individual. Uma falha de sincronização mantém as medalhas confirmadas e sinaliza a indisponibilidade do progresso.

## Regras de avaliação

- A janela padrão inclui hoje e os 29 dias anteriores no fuso do painel (`TZ`, por exemplo `America/Sao_Paulo`). O início é inclusivo e o fim é exclusivo. A semana começa na segunda-feira.
- Cada filme e episódio concluído conta uma vez por janela, pelo tipo e identificador de mídia. Décadas, diretores e lançamentos dependem também dos metadados correspondentes. Pioneiro considera o início da reprodução entre a inclusão no servidor e o fim da janela de 48 horas, inclusive. Reproduções anteriores à inclusão e datas ausentes ou inválidas não contam. A ordem entre espectadores é irrelevante.
- Viajante do Tempo considera anos de 1888 até o ano local da reprodução. Fã do Diretor normaliza Unicode, maiúsculas e espaços, descartando nomes inválidos e repetidos no mesmo filme. Cada diretor pode receber um crédito por filme.
- A conclusão exige 85% por padrão. Com duração total conhecida, o tempo líquido precisa cobrir esse percentual. A posição final permite unir trechos do conteúdo. Sem posição, só se somam durações da mesma reprodução identificada. Percentuais isolados nunca são somados. Episódios curtos com duração conhecida seguem a mesma regra.
- No modo normal, sem duração total, somente o histórico medido do Tautulli pode comprovar a conclusão. Exigimos pelo menos 900 segundos líquidos por padrão e percentual suficiente após descontar sobreposições. Se o provedor informar a posição final em milissegundos, convertemos para segundos e exigimos que o menor valor entre posição e tempo líquido alcance pelo menos 85% do maior, com o mesmo limiar configurado para conclusão. Posição ausente difere de zero. Com 900 segundos e 100%, posições de zero ou um segundo ficam pendentes.
- Em **Gamificação → Conquistas → Configurações gerais**, ative **Validação rigorosa de reproduções** para exigir a duração total nas metas por conteúdo concluído. Com 900 segundos líquidos, posição de 1.054 segundos e 85% informados pelo Tautulli, o modo normal aceita o evento sem duração e o rigoroso aguarda metadados. Se o filme dura 1.240 segundos, ambos rejeitam os 72,6% efetivamente assistidos.
- As novas medalhas por conclusão registram a política em `strict_completion`. Uma mudança de modo preserva medalhas e lançamentos. Desligar a opção mantém a exigência de duração nas reproduções que ficaram pendentes sob a regra rigorosa. A opção não afeta metas de sessão e tempo, estatísticas gerais ou XP por reprodução.
- Uma posição zerada pode representar uma conclusão legítima. No Tautulli e no Playback Reporting, aceitamos o fim do conteúdo como posição quando a duração total é conhecida, o percentual é 100% e o provedor confirma `watched_status=1`. Ainda exigimos cobertura líquida suficiente. O Playback Reporting calcula o percentual com a duração do Jellyfin. Sem ela, a conclusão aguarda metadados. Históricos nativos com tempo estimado do Plex e Jellyfin ficam de fora. A sincronização pode reavaliar a reprodução quando o cache de metadados for renovado.
- O cálculo desconta intervalos concomitantes e trechos repetidos. A conclusão fica na janela do segundo assistido que atingiu a meta. Se as pausas ou a falta de duração impedirem localizar esse segundo, usamos o fim confirmado. Uma sessão atravessando meia-noite pode contribuir com tempo nos dois dias. O contexto de retomadas inclui até um período configurado antes da janela, com mínimo de dois dias. As datas internas são UTC.
- Coruja usa o início local da sessão, das 02h inclusive às 05h exclusive. Guerreiro de Fim de Semana exige a porcentagem e o mínimo de horas da tabela abaixo, somando sábado e domingo. O tempo é dividido à meia-noite local. Ambas as categorias exigem sessões de pelo menos 15 minutos, descontadas as sobreposições.
- O nível permanente usa os níveis 2, 5 e 8 da tabela vitalícia. Quando uma categoria usa temporada, a avaliação respeita os limites persistidos do XP. Sem uma temporada aplicável, essa categoria aguarda.
- As medalhas são cumulativas. Ouro direto registra Bronze, Prata e Ouro e gera um aviso de Ouro por categoria. O aviso de nível continua a cargo do XP. Uma queda no progresso ou o encerramento da janela não remove medalhas. Por padrão cada medalha é permanente, inclusive na troca de temporada.

| Medalha | Tempo elegível no fim de semana | Mínimo no fim de semana | Recompensa padrão |
| --- | --- | --- | --- |
| Bronze | 55% | 3 h | 25 XP |
| Prata | 65% | 6 h | 75 XP |
| Ouro | 75% | 10 h | 150 XP |

## Configuração

Abra **Configurações → Gamificação → Conquistas** como administrador. Salve os ajustes antes de usar as ferramentas. Se editar o `config.json` diretamente, reinicie o painel para aplicar o intervalo do agendador. As metas existentes de Bronze, Prata e Ouro mantêm as mesmas chaves.

| Chave | Padrão | Valores |
| --- | --- | --- |
| `ACHIEVEMENT_ENABLED` | `true` | Pausar o sistema conserva o histórico |
| `ACHIEVEMENT_DISABLED` | `[]` | Categorias desativadas |
| `ACHIEVEMENT_PUBLIC` | `true` | Permite mostrar medalhas nos perfis visíveis a outros usuários autenticados |
| `ACHIEVEMENT_SHOW_LOCKED`, `ACHIEVEMENT_SHOW_PROGRESS` | `true` | Exibem categorias bloqueadas e o progresso por categoria |
| `ACHIEVEMENT_PERMANENT_<MEDALHA>` | 2, 5, 8 | Níveis da tabela vitalícia |
| `ACHIEVEMENT_SYNC_MINUTES` | 30 | 1 a 1440 minutos |
| `ACHIEVEMENT_IDLE_MINUTES` | 360 | 30 a 1440 minutos entre consultas a contas inativas |
| `ACHIEVEMENT_STRICT_COMPLETION` | `false` | Exige duração total confiável para confirmar conclusões |
| `ACHIEVEMENT_UNKNOWN_SECONDS` | 900 | 60 a 86400 segundos de segurança quando falta a duração total |
| `ACHIEVEMENT_RETENTION_DAYS` | 0 | 0 desativa a compactação. De 1 a 36500 dias, sujeito às proteções abaixo |
| `ACHIEVEMENT_PERIOD_DAYS` | 30 | 1 a 3650 dias |
| `ACHIEVEMENT_COMPLETION_PERCENT` | 85 | 1 a 100 |
| `ACHIEVEMENT_SESSION_MINUTES` | 15 | 1 a 1440 minutos |
| `ACHIEVEMENT_OWL_START` | 2 | Hora inicial de 0 a 23 |
| `ACHIEVEMENT_OWL_END` | 5 | Hora final de 0 a 24. Um fim anterior ao início atravessa a meia-noite |
| `ACHIEVEMENT_PIONEER_WINDOW_HOURS` | 48 | Horas após a inclusão |
| `ACHIEVEMENT_PERIODS` | `{}` | Período por categoria, com `periodic`, `day`, `week`, `month` ou `season` |
| `ACHIEVEMENT_WEEKEND_<MEDALHA>_PERCENT` | 55, 65, 75 | Percentual inteiro de 1 a 100 |
| `ACHIEVEMENT_WEEKEND_<MEDALHA>_HOURS` | 3, 6, 10 | Horas inteiras positivas |
| `ACHIEVEMENT_REWARDS_ENABLED` | `true` | Crédito de XP em medalhas novas |
| `ACHIEVEMENT_XP_<MEDALHA>` | 25, 75, 150 | XP por medalha, de 0 a 1.000.000 |
| `ACHIEVEMENT_XP_SEASONAL` | `false` | Também credita na temporada ativa, se habilitada |
| `ACHIEVEMENT_RECURRING` | `[]` | Lista de categorias com repetição permitida |
| `ACHIEVEMENT_RARITY_ENABLED` | `true` | Habilita os agregados de raridade |
| `ACHIEVEMENT_RARITY_MIN_USERS` | 5 | Mínimo de contas elegíveis para classificar medalhas, de 1 a 1.000.000 |
| `ACHIEVEMENT_NOTIFY_INTERNAL` | `true` | Permite o aviso interno |
| `ACHIEVEMENT_NOTIFY_WHATSAPP`, `ACHIEVEMENT_NOTIFY_WEBHOOK` | `false` | Exigem canal configurado e adesão do usuário |

Substitua `<MEDALHA>` por `BRONZE`, `SILVER` ou `GOLD`. Mantenha as metas em ordem crescente.

Por exemplo, `"ACHIEVEMENT_PERIODS": {"series_binger": "season", "night_owl": "week"}` usa a temporada para Rei das Séries e a semana para Coruja. As outras categorias de reprodução continuam na janela padrão. Seus identificadores são `movie_marathon`, `weekend_warrior`, `time_traveler`, `director_fan` e `pioneer`. A categoria `permanent` sempre acompanha o nível vitalício.

### Recorrência e extrato

Com `"ACHIEVEMENT_RECURRING": ["night_owl"]` e o exemplo acima, Coruja pode pagar uma vez por medalha por semana. Para categorias recorrentes com período `periodic`, usam-se ciclos fixos de `ACHIEVEMENT_PERIOD_DAYS` dias, contados desde 01/01/1970 no calendário local. Isso evita pagar novamente pela mesma janela móvel. Ligar a recorrência no meio de uma janela já paga não reabre essa janela. Nível permanente nunca se repete.

O [extrato de XP](xp-e-niveis.md) recebe eventos `achievement` com uma chave derivada de conta, medalha e escopo. Mudanças de meta, versão ou valor não alteram a chave. Ouro direto rende até 250 XP. Se Bronze e Prata já foram registrados, rende até 150 XP. Os tetos diários de XP e bônus são compartilhados com o ledger. O valor limitado fica no extrato, sem pagamento posterior da diferença. A recompensa usa a data local do crédito. A primeira reprodução do dia mantém seu próprio bônus.

O saldo vitalício determina o nível após o crédito. A medalha de nível não paga XP nem duplica o aviso de subida de nível. O encerramento de temporada preserva esse saldo e todas as medalhas. Eventos de temporadas anteriores não transferem prêmio sazonal para o ciclo novo. Com XP ou recompensas desligados, novos desbloqueios continuam registrados sem crédito retroativo.

### Raridade e notificações

`GET /api/statistics/achievements/rarity` exige sessão autenticada. Retorna `enabled` e um mapa `medals` com `eligible`, `holders`, `percent` e `rarity`. Cada conta ativa do servidor conta uma vez. Contas de sistema e exclusões de XP aplicáveis ficam de fora. Não há nomes ou históricos individuais. Os dois agregados são reaproveitados por até cinco minutos, com invalidação após mudanças nas medalhas ou na elegibilidade.

| Percentual de titulares | Classificação |
| --- | --- |
| A partir de 50% | Comum (`common`) |
| De 25% até antes de 50% | Incomum (`uncommon`) |
| De 10% até antes de 25% | Rara (`rare`) |
| De 5% até antes de 10% | Épica (`epic`) |
| Abaixo de 5% | Lendária (`legendary`) |

A classificação usa a proporção antes do arredondamento. Quando a amostra de todo o servidor fica abaixo de `ACHIEVEMENT_RARITY_MIN_USERS`, o resumo informa o mínimo uma única vez e oculta o filtro **Mais raras**. Se apenas parte das medalhas for afetada, cada uma delas indica **Dados insuficientes** ou **Amostra insuficiente**. Com amostra suficiente e nenhum titular, mostra **Ainda não conquistada**. Nos três casos, `rarity` é nula e o cartão fica fora de **Mais raras**. Alterar o mínimo muda a chave do cache. Com o recurso desligado o mapa fica vazio.

Em `/api/statistics/achievements/preferences`, `GET` consulta as preferências da própria conta. `POST` aceita JSON com booleanos, por exemplo `{"internal": true, "whatsapp": false, "webhook": false}`. Os avisos agrupam medalhas da mesma categoria por execução e informam o XP recebido. Quando há limitação, também mostram o previsto, a parcela limitada e o motivo disponível. O link interno aponta para a medalha no perfil.

Os canais externos usam a fila persistente de XP e conferem de novo as preferências antes de enviar. O webhook configurado pelo administrador recebe o identificador da conta, a mensagem e uma chave de entrega, também enviada como `Idempotency-Key`. O destinatário deve deduplicar pela chave. Recusas permitem tentativas limitadas. Se a entrega ficou sem confirmação, o estado passa a `uncertain` e não ocorre reenvio automático.

## Ferramentas administrativas

**Ferramentas e processamento** mostra o estado do último lote automático e a última operação da fila de revisão. A busca retorna até 50 contas ativas por vez. O histórico lista 20 desbloqueios por página, com identificação de concessões manuais e justificativa das revogações em vigor.

1. Escolha uma conta ou marque todas as elegíveis. O painel pede confirmação para o lote. A lista é fixada no agendamento. Contas que deixarem de ser elegíveis são ignoradas.
2. Use **Simular** para consultar as evidências locais da janela atual. O painel conta medalhas elegíveis agora, registros já existentes, novas concessões, XP potencial, inconsistências e falhas. A operação grava a tarefa e a auditoria. Medalhas, saldos, notificações, progresso e marcadores permanecem intactos. Contas ainda sem sincronização requerem atenção.
3. **Recalcular** aplica as regras às mesmas fontes locais, sem buscar histórico externo e sem avançar o marcador de reprodução. Por padrão, os novos registros não pagam XP. Uma autorização adicional permite premiar as novas medalhas qualificadas nessa execução. Uma medalha registrada sem prêmio continua sem prêmio. A simulação é uma estimativa, pois a janela e o saldo diário podem mudar até a execução.
4. O agendador processa até dez contas a cada dez segundos. Cada conta e o avanço da tarefa são confirmados juntos. Uma interrupção permite retomar a partir da próxima conta. Alterações de servidor ou das configurações de XP e conquistas interrompem o lote quando detectadas. Confira os resultados e agende outra operação se necessário.
5. Selecione a conta e informe uma justificativa. **Conceder** inclui as medalhas inferiores ausentes. Para revogar ou restaurar uma única ocorrência, escolha a linha correspondente no histórico. A validação confere conta, medalha, ID e escopo. Para revogar ou restaurar todas as ocorrências da medalha escolhida, confirme a operação em massa. Revogações impedem a reconcessão automática no mesmo escopo.
6. Bloquear futuras concessões preserva as anteriores. Remover o bloqueio permite novos desbloqueios e mantém as revogações individuais. Cada ação registra responsável, data, alvo, escopo e motivo. A restauração conserva a data original e o extrato. Para compensar um valor, use o ajuste justificado do sistema de XP.

O relatório automático distingue alterações, contas sem alterações, inatividade, exclusões por configuração, concorrência, tempo excedido na comunicação e falhas temporárias ou definitivas. Apenas os dois primeiros grupos entram no total processado. A tarefa sinaliza pendências quando necessário. O indicador de consultas contabiliza leituras lógicas de atividade, páginas de histórico e blocos de metadados. Ele exclui a descoberta de contas e eventuais tentativas internas dos clientes HTTP.

Abra **Diagnóstico da última execução** para conferir a data, a duração, os totais e as causas. Cada conta entra uma vez no resultado final. Uma conta processada pode ter sessões pendentes. Uma falha recuperada aparece nas ocorrências e nas tentativas recuperadas. Por isso a soma das ocorrências pode exceder o total de contas com falha. Os eventos recebidos incluem páginas lidas novamente. Os processados incluem evidências já conhecidas conferidas na transação concluída. Os valores de medalhas e XP só entram no relatório após a confirmação no banco.

O monitor consulta o progresso a cada 5 segundos durante os primeiros 30 segundos, a cada 10 segundos até completar 5 minutos e depois a cada 15 segundos. Ele para ao terminar a tarefa, fechar o painel ou ocultar a aba. O botão **Atualizar estado** permite uma nova leitura. O limite do `GET` administrativo é de 30 consultas por minuto e 900 por hora por administrador. As consultas `view=progress`, `view=users` e `view=report` compartilham o limite. O `POST` permanece sob os limites globais de 50 por hora e 200 por dia.

A central usa `GET /api/achievements/mine`. A leitura e a alteração de tarefas e medalhas usam `GET` e `POST /api/achievements/admin`. O histórico usa `GET /api/achievements/history`. Os dois últimos caminhos exigem administrador. As alterações usam JSON. Para o lote, confirme `all` e `confirm`. Para pagar novos desbloqueios no recálculo, confirme também `pay` e `confirmXP`.

Para a própria conta, use `GET /api/achievements/mine/history?category=movie_marathon&page=0`. No endpoint administrativo, as ações `revoke_one` e `restore_one` exigem `occurrence` e `scope` do histórico. As ações `revoke_all` e `restore_all` exigem `confirm: true`. Use `block` ou `unblock` para controlar futuras concessões. As ações legadas `revoke` e `restore` mantêm a operação combinada com o bloqueio.

### Evidências e retenção

A atualização de uma reprodução usa a identidade fornecida pela fonte. Uma correção substitui os dados anteriores. Uma remoção, trailer ou extra confirmado invalida a evidência e preserva a identificação, a origem e o motivo. O progresso é reavaliado sem revogar conquistas nem debitar XP. Nenhuma das fontes atuais garante que uma ausência seja uma exclusão. Por isso o painel mantém os dados em caso de ausência, mudança de fonte ou expiração remota. Páginas incompletas ou indisponíveis impedem a confirmação do lote daquela conta.

Em Ferramentas, simule o prazo antes de ativar a compactação. A consulta administrativa `GET /api/achievements/retention?days=0` usa a proteção mínima e mostra quantidade ativa, data mais antiga, última manutenção, elegíveis e tamanho dos dados JSON em bytes. Esse tamanho exclui índices, marcadores já compactados e páginas livres do SQLite. A simulação não altera os dados.

Com um prazo positivo, cada lote automático pode compactar até 200 registros de contas elegíveis. O prazo efetivo cobre pelo menos o maior valor entre 31 dias e o período configurado, mais o contexto de retomada e três dias de margem. Temporadas abertas ou recentes ampliam a proteção. Marcadores atrasados, fechamentos pendentes e operações de revisão também protegem evidências. A compactação substitui os detalhes por um marcador e conserva conta, ID e data para deduplicação. Não altera conquistas, níveis permanentes, auditorias ou lançamentos. O painel não executa `VACUUM`.

O painel filtra as contas na própria atualização em lote. Uma reprodução identificada em andamento, um evento com término ainda por confirmar ou uma falha individual protege a conta afetada. Outras contas com marcadores em dia continuam elegíveis. Sem identificação segura da sessão, com o banco ocupado ou quando o painel interrompe as consultas por indisponibilidade da fonte, a compactação aguarda outro lote. Quando todas as contas estão em frequência reduzida e a retenção está habilitada, uma consulta compartilhada de atividade permite conferir as sessões do Tautulli sem reler o histórico.

Mantenha o padrão zero se pretende ampliar a janela ou investigar eventos antigos. Os detalhes compactados deixam de estar disponíveis para recálculos históricos e sua recuperação exige uma cópia anterior. Faça backup antes de ativar.

## Atualização e recuperação

Pare o painel e guarde uma cópia consistente do diretório de configuração, incluindo o SQLite e seus arquivos auxiliares. Guarde também a versão instalada. Na instalação manual, instale as dependências da versão, execute `npm ci`, `npm run build` e `flask db upgrade` antes de iniciar o agendador. A imagem Docker faz o build na construção e a migração ao iniciar.

A revisão `d81fe447a630` acrescenta data e justificativa opcionais de revogação. A revisão seguinte, `af51bcde6720`, adiciona `checked_at` e `policy_hash` aos marcadores, `archived` às evidências e a tabela `achievement_blocks`. Ela converte as revogações anteriores em bloqueios adicionais de novas concessões para preservar o comportamento anterior. Essa revisão não compacta evidências nem concede recompensas. Confira `flask db current`, abra a central e verifique o primeiro lote automático. Para reverter, pare os serviços, preserve uma cópia do estado atual e restaure a versão e o diretório de configuração salvos juntos. As revisões não oferecem downgrade destrutivo. Registros posteriores ao backup devem ser conciliados antes de retomar a operação.

A revisão `b5e9af160c42` completa as medalhas antigas de forma silenciosa, sem alterar o XP ou as datas existentes. As novas medalhas inferiores herdam a data da superior. O campo `criteria` fica nulo para concessões históricas sem regra conhecida. Novos desbloqueios gravam a meta e o período usados.

A revisão seguinte, `c6a12fa91d30`, troca a unicidade antiga por conta, medalha e escopo. Preserva registros duplicados de nomes anteriores sob escopos históricos, completa lacunas sem pagamento, registra a origem e permite vincular o evento de XP. Também adiciona preferências, identificação do servidor, índices e a tabela `achievement_metadata`. A reversão exige restaurar o backup.

O APScheduler executa `sync_achievements_job` mesmo com o XP desligado. A rotina prioriza novas atividades vistas pelo XP e compartilha a seleção da fonte, a paginação e a identificação de eventos. O primeiro lote lê a janela aplicável. Os seguintes retomam o marcador por perfil com 48 horas de sobreposição e revisam a janela mais ampla a cada 24 horas. A recuperação após uma parada inclui os períodos perdidos. Sessões ativas limitam o avanço do marcador. A atividade do Tautulli é compartilhada pelas contas do lote. Após dois dias sem reproduções, perfis com marcador em dia passam à frequência reduzida. Na mudança de dia, o progresso pode ser atualizado localmente. O painel segue consultando a fonte mesmo com o XP desligado. A recuperação é dividida em blocos de até 31 dias de avaliação, incluindo o contexto de cada janela.

Em **Diagnóstico da última execução**, reproduções normais aparecem em **Sessões ativas normais** e permitem o estado **Concluído**. Uma sessão pode estar ao mesmo tempo sem conta e sem início. Os dois indicadores descrevem o problema e o total de sessões incompletas nos logs conta cada sessão uma vez. **Eventos aguardando recuperação** identifica registros cujo término ultrapassa o instante de referência do lote. O campo legado `pending_events` continua incluindo as reproduções em andamento.

XP e conquistas usam o mesmo início UTC para o histórico do Tautulli. O painel prefere `started` e aceita `date` se o primeiro for inválido. A duração precisa caber no intervalo quando houver término informado. Se faltarem ambos os campos, o lote de conquistas admite uma segunda leitura. Um horário explicitamente inválido sem alternativa confiável produz `invalid_history_time` e preserva o marcador, sem repetir a página no mesmo lote. Confira os horários na fonte e acompanhe a próxima sincronização regular após a correção.

Quando uma sessão não tem início válido em `started` ou `date`, o painel conserva o marcador anterior ou o limite inferior da primeira consulta. Se outra sessão conhecida for mais antiga, seu início também limita o marcador. Uma sessão sem conta identificável exige a mesma precaução em todas as contas consultadas. Apenas os eventos concluídos e comprovados podem pontuar. O painel verifica as pendências no próximo ciclo e evita confirmar prematuramente o fechamento da temporada de XP.

Um lote de conquistas pode renovar uma vez a consulta global de atividade se a resposta for inválida. Falhas recuperáveis de histórico ou metadados permitem uma segunda tentativa ao fim do lote, com paginação desde a primeira página da conta. Após três erros consecutivos de comunicação ou resposta do provedor, o painel adia as demais consultas remotas. A espera acumulada para novas tentativas é limitada a um segundo por execução. Se o prazo indicado por `Retry-After` exceder esse orçamento, a tarefa registra o prazo e aguarda um ciclo posterior. Erros de autenticação ou configuração exigem revisão pelo administrador.

O histórico é lido em páginas de até 500 linhas, validadas em um banco temporário antes da transação principal. A gravação usa blocos de 400 evidências. Com Tautulli, os metadados dos conteúdos assistidos vêm do Plex em blocos de até 100 IDs. O Playback Reporting usa o Jellyfin em blocos de até 200. O índice compartilhado guarda só metadados necessários por servidor e conteúdo, com validade de 24 horas ou 15 minutos se faltar a data de inclusão ou a duração. A consulta independe do tamanho da lista de lançamentos.

A sincronização também procura evidências locais sem duração da fonte em uso em blocos de 400, inclusive fora das últimas 48 horas. O limite inclui o início da janela do último marcador após uma parada prolongada, com margem para retomadas. Correções e invalidações recebidas têm prioridade. A recuperação complementar usa o mesmo cache por servidor e conteúdo. Quando ainda falta a duração após essa consulta, o cache evita repetir a busca por seis horas. Uma duração recuperada permite reavaliar os trechos sem duplicar o crédito.

O identificador do servidor deriva do tipo e endereço configurados. Se o endereço mudar, a sincronização de perfis já vinculados ao endereço antigo fica suspensa para evitar cruzar históricos. Confirme a identidade do servidor antes de migrar os vínculos.

A tabela `achievement_plays` guarda evidências medidas. A tabela `achievement_states` guarda o marcador UTC e o progresso. As gravações do perfil, incluindo os avisos, são confirmadas juntas. A recuperação depende das linhas que o provedor ainda disponibiliza ou que o painel conseguiu registrar.

Plex nativo e Jellyfin sem Playback Reporting fornecem estimativas de tempo. Elas continuam nas estatísticas gerais e não comprovam uma reprodução para medalhas. Use Tautulli com Plex ou Playback Reporting com Jellyfin para medir as sessões. A consulta de detalhes indica `history_status` como `available`, `empty` ou `unavailable` e conserva as conquistas e o último progresso confirmado.

### Verificação após implantação

1. Em **Conexões**, use **Testar Conexão** para consultar `status`. Em seguida, use **Diagnóstico avançado**. Confira `get_activity`, `get_history` com uma linha e, quando houver um item aplicável, os metadados do Plex. Nenhuma dessas consultas concede recompensas.
2. Confira ao menos dois ciclos automáticos, incluindo um com reproduções simultâneas. Em `achievements.sync`, procure o resumo pelo campo `job`. Para cada falha, verifique `user_ref`, `provider`, `stage`, `reason`, `http`, `page`, `attempt` e `result`. A referência usa a chave da instalação e muda com a rotação da chave.
3. Para `invalid_session_start`, acompanhe a próxima leitura após o encerramento da sessão. Para `history_changed`, confirme se a segunda leitura registrou `result=recovered`. Confira a progressão e o extrato de XP. A releitura da mesma reprodução deve manter um único crédito por desbloqueio.
4. Durante uma simulação administrativa, confirme que a busca de contas permanece estável e que as consultas param ao fechar a seção. Uma resposta 429 informa o tempo mínimo de espera.
5. Se a retenção já estiver habilitada, compare `active_sessions`, `unidentified_sessions`, `unknown_starts`, `recovery_events` e `archived` com as contas elegíveis. Verifique as janelas de segurança e a fila de fechamento antes de interpretar uma contagem zero.
6. As filas `achievement_review` e `xp_tasks` rodam a cada 10 segundos, defasadas em 5 segundos. O APScheduler reúne execuções acumuladas e admite uma instância por fila com tolerância de 30 segundos. Procure `delay_ms`, `duration_ms`, `result=missed`, `result=busy` e `result=locked`. Atrasos de pelo menos 2 segundos e durações de pelo menos 10 segundos geram aviso. Se coincidirem com a renovação da lista de usuários, compare o horário de `stage=profiles` com as métricas do contêiner e do SQLite antes de atribuir a causa.

## Validação visual

As capturas usam contas fictícias e respostas locais. Confira a central nos temas [claro](conquistas/central-clara.png) e [escuro](conquistas/central-escura.png), o [modal no celular](conquistas/detalhes-celular.png), as [configurações](conquistas/configuracoes.png) e uma [simulação](conquistas/simulacao.png). Consulte também o [histórico pessoal](conquistas/historico-celular.png), os [limites de XP](conquistas/limites-celular.png), o [histórico administrativo](conquistas/historico-admin.png) e o [relatório de processamento](conquistas/processamento.png).

Veja o perfil de outro usuário em [tema claro](conquistas/perfil-claro.png) e [tema escuro](conquistas/perfil-escuro.png). Compare a [meta alterada de 20 para 30 filmes](conquistas/meta-alterada.png) com a [abertura de um novo ciclo](conquistas/novo-ciclo.png).

| Central de conquistas | XP e níveis |
| --- | --- |
| ![Cartões de conquistas](conquistas/central-escura.png) | ![Nível permanente e temporada](conquistas/xp-e-niveis.png) |

Para reproduzir a validação, use um ambiente de testes com as dependências de desenvolvimento e de navegador do projeto. Após instalar o Chromium com Playwright e gerar os recursos com `npm ci` e `npm run build`, execute o comando abaixo. As verificações usam a resolução solicitada. As capturas de seções longas ampliam a altura para incluir todo o conteúdo.

```sh
PAINEL_EXIGE_NAVEGADOR=1 ACHIEVEMENT_SCREENSHOTS=/tmp/conquistas python -m pytest tests/test_conquistas_visual.py -q
```

### Expansão e recolhimento

Compare as configurações com o grupo [fechado](conquistas/fechado.png), [aberto](conquistas/aberto.png) e [aninhado](conquistas/aninhado.png). Os vídeos abaixo usam os quadros e tempos de captura do Playwright em Chromium com dados fictícios.

| Exemplo | Celular (390 × 844) | Desktop (1366 × 768) |
| --- | --- | --- |
| Abrir, fechar e inverter rapidamente | [Vídeo](conquistas/390-normal.mp4) | [Vídeo](conquistas/1366-normal.mp4) |
| Retenção dentro de ferramentas | [Vídeo](conquistas/390-nested.mp4) | [Vídeo](conquistas/1366-nested.mp4) |
| Movimento reduzido | [Vídeo](conquistas/390-reduced.mp4) | [Vídeo](conquistas/1366-reduced.mp4) |

Em grupos nativos com `data-expand`, o navegador controla `open`, teclado e eventos `toggle`. O CSS anima a linha de grade de `::details-content` entre `0fr` e `1fr`. A abertura dura 280 ms com `cubic-bezier(.2, 0, 0, 1)` e o fechamento dura 220 ms com `cubic-bezier(.4, 0, .2, 1)`. A seta gira em 220 ms e a opacidade muda em 180 ms. Com movimento reduzido ou sem suporte aos recursos necessários, os grupos mantêm a interação imediata.

Para testar alturas intermediárias, teclado, reversões, carregamento dinâmico e preservação dos campos, use o mesmo ambiente da central.

```sh
PAINEL_EXIGE_NAVEGADOR=1 EXPANSION_SCREENSHOTS=/tmp/expansao python -m pytest tests/test_expansao_visual.py -q
```
