# Sistema de XP e níveis

Em **Minha Conta** ou **Estatísticas**, abra **Progresso, extrato e ranking de XP**. O nível permanente usa o saldo vitalício. A competição usa o saldo e os níveis da temporada ativa. O ranking por tempo assistido continua disponível.

O extrato permite combinar filtros por atividade (inclusive ignoradas), datas locais inclusivas, temporada, fonte, bônus recebido e limitações. Abra a linha para consultar a duração informada pela fonte, os segundos aproveitados, a biblioteca quando conhecida e a composição do crédito. Eventos antigos sem composição conservam o bônus agregado. A indicação de estimativa acompanha o tempo quando a fonte não mede a reprodução. Cada página traz até 25 linhas. O saldo de abertura fica fora dos resumos de hoje, semana e mês. O XP é exibido em inteiros. Duas linhas de meio ponto aparecem com zero em cada linha e somam um ponto no saldo. As estimativas são identificadas. A conta comum só pode consultar o próprio extrato.

Abra **Saldo detalhado** para ver a fração acumulada e quanto falta para completar o próximo ponto. Por exemplo, 45 segundos a 1 XP/min somam 0,75 XP ao saldo e ficam a 0,25 XP de um ponto se o saldo anterior era inteiro. Os decimais na tela e no CSV administrativo seguem o idioma e são arredondados a até dez casas. Para conferência exata, consulte também as unidades inteiras do evento. O CSV mantém as colunas de XP inteiro e inclui valores detalhados de base, bônus e total.

As [recompensas por medalha](conquistas.md) aparecem no extrato como Conquista. Por padrão, aumentam apenas o XP permanente. Quando a proteção está ativa, elas compartilham os tetos de XP diário e de bônus com as reproduções.

## Como configurar

Abra **Configurações → Gamificação → Sistema de XP e Níveis**. Confira o fuso horário do servidor antes de escolher as datas. As mudanças de pontuação valem para novos lançamentos. A edição dos nomes, ícones ou limites dos níveis atualiza o nível exibido para os saldos atuais. Use **Ver impacto** antes de salvar. As duas tabelas aceitam até 100 níveis, com início em zero e requisitos inteiros distintos. Os modelos padrão e de 15 níveis exigem confirmação.

| Opção | Padrão e funcionamento |
| --- | --- |
| `XP_ENABLED`, `XP_SOURCE` | Ligado, automático. Em Plex é possível fixar Plex ou Tautulli. No Jellyfin a detecção do plugin é automática. |
| `XP_LOOKBACK_HOURS`, `XP_SYNC_HOURS` | Janela de 48 h, ajustável de 1 a 8760 h. Sincronização a cada 24 h às 04h30 locais, ou intervalo de 1 a 168 h. |
| `XP_LIBRARIES`, `XP_SKIP_USERS` | Vazios. Informe nomes ou códigos separados por vírgula. Uma lista de inclusão exige que a fonte informe a biblioteca. |
| `XP_PER_MINUTE_WATCHED`, `XP_BONUS_PER_COMPLETED_ITEM`, `XP_COMPLETION_THRESHOLD_PERCENT` | 1 por minuto com até seis casas decimais, 20 por conclusão e 90% de conclusão. As configurações existentes têm precedência. |
| `XP_BALANCED` | Desligado. Ao ativar, o bônus por tipo substitui o bônus único. Zero desliga cada prêmio. |
| `XP_MOVIE`, `XP_EPISODE`, `XP_SHORT`, `XP_FIRST` | 30 por filme, 10 por episódio, 5 por episódio com duração conhecida inferior a 15 min e 10 pela primeira reprodução válida do dia. |
| `XP_SEASON_BONUS`, `XP_SERIES` | 100 por temporada de uma série, 300 por série encerrada, condicionados ao catálogo e à conclusão registrada de todos os episódios. |
| `XP_LEVEL_TABLE`, `XP_SEASON_LEVEL_TABLE` | Tabelas permanente e competitiva. A sazonal parte da permanente quando ainda não foi definida. |
| `XP_RESET_ENABLED`, `XP_RESET_MONTHS`, `XP_SEASON_MODE` | Desligado, lista vazia, modo `months`. Selecione os meses de início ou use os atalhos mensal, trimestral, semestral e anual. |
| `XP_SEASON_NAME`, `XP_START`, `XP_END` | Vazios. Nome automático por mês e ano. O modo `custom` exige início e fim locais. Em `manual`, o início é opcional e o encerramento depende do administrador. |
| `XP_SEASON_CLOSING_GRACE_HOURS` | 24 h, de 0 a 720 h inteiras. O prazo é fixado na virada. Zero antecipa a conferência, mas ainda exige a sincronização final. |
| `XP_PROTECT` | Desligado. Ative em **Proteção contra Abuso**. A deduplicação técnica está sempre ativa. |
| `XP_REWATCH`, `XP_REPEAT_BONUS`, `XP_COOLDOWN_DAYS` | Reassistir e repetir bônus permitidos, com intervalo de 30 dias entre bônus do mesmo item quando as proteções estão ligadas. |
| `XP_DAILY`, `XP_DAILY_BONUS`, `XP_MINUTES` | 600 XP totais por dia, bônus sem teto separado, mínimo de 5 min ou a duração conhecida do item se for menor. Zero remove o limite correspondente. |
| `XP_OVERLAP_TOLERANCE_SECONDS` | 0 segundo. Aceita inteiros de 0 a 300. Com o desconto ativo, os segundos em comum sempre são removidos. Até o limite inclusive, a sobreposição fica registrada como tolerada. Acima dele, pode gerar alerta. |
| `XP_NOTICE_MAX_ATTEMPTS` | 5 tentativas por canal. Aceita inteiros de 1 a 10. |
| `XP_OVERLAP`, `XP_PAUSES`, `XP_FLAG` | Ligados dentro das proteções. Descontam os segundos em comum, descontam pausas disponíveis e sinalizam sobreposição ou reprodução acima de 12 h para análise. |
| `XP_SKIP_LIBRARIES`, `XP_SKIP_TESTS`, `XP_SKIP_ADMIN` | Lista vazia, contas de teste e administrador incluídos. |
| `XP_MISSIONS`, `XP_ACTIVE_MINUTES`, `XP_MISSIONS_CAPPED` | Missões desligadas, 5 min por dia ativo e prêmios sujeitos aos limites diários quando ligados. |

As proteções afetam somente a pontuação. Eventos ignorados e sinalizações ficam disponíveis para revisão. Nenhuma suspeita altera acesso, cobrança, permissão ou assinatura.

### Como conferir uma pontuação

- O extrato e o CSV detalham o XP concedido. Cada reprodução usa primeiro o saldo disponível do limite diário para a base, depois para conclusão do item, primeira reprodução válida do dia, temporada de uma série e série completa, nessa ordem. A parcela de bônus também respeita o teto próprio. Missões, sequências e ajustes são lançamentos separados. As frações continuam no banco.
- Só um bônus de conclusão efetivamente concedido para o mesmo item aciona o intervalo ou a proibição de repetir esse bônus. Receber 10 XP por começar o dia com um filme não impede receber os 30 XP ao terminá-lo. A comprovação de temporada e série usa o conjunto de episódios do catálogo. Um episódio repetido não completa a coleção outra vez.
- Um bônus antigo sem detalhamento conserva o valor agregado. Ele não serve como prova de que uma conclusão foi premiada. Isso pode permitir o primeiro novo bônus de conclusão durante um intervalo iniciado antes da atualização. A deduplicação técnica continua valendo para os eventos antigos.
- Com a proteção contra sobreposição, cada segundo medido só entra uma vez por perfil, mesmo entre aparelhos, páginas ou sincronizações. Duas sessões de uma hora com um minuto em comum rendem 119 minutos. Vale a data de início registrada pela fonte. O trecho já creditado mantém sua atribuição original quando outro registro chega com atraso.
- O tempo mínimo é verificado na reprodução original. Na parte não coberta, o percentual informado é multiplicado pela proporção de tempo que restou antes de testar a conclusão. Cobertura total não concede tempo nem bônus. O detalhe interno guarda duração original, duração elegível, interseção e segundos inteiros remunerados pela base após os tetos. A fração exata de XP fica nas unidades do lançamento.
- O início e o fim medidos delimitam a sessão. Quando se conhece apenas o total das pausas, a duração líquida é contada a partir do início. Não há como localizar os trechos pausados com exatidão. Durações estimadas ficam fora dessa comparação.

### Bibliotecas participantes

Na seção **Geral**, marque as bibliotecas detectadas ou mantenha a lista de nomes e códigos separados por vírgulas. O nome deve ser completo. Maiúsculas e minúsculas são equivalentes e acentos e emojis são preservados. Para um nome que contém vírgula, selecione pelo código. Deixe a inclusão vazia para permitir todas. Com as proteções ligadas, a exclusão prevalece sobre a inclusão.

A interface avisa sobre nomes e códigos ausentes sem apagá-los. O painel recusa uma alteração dos filtros que deixaria todas as bibliotecas de fora. No Plex, o painel cruza a seção com o catálogo. No Jellyfin, com ou sem Playback Reporting, compara a pasta da biblioteca e as raízes de mídia. Quando necessário, verifica os itens em lotes por biblioteca. O identificador da série ou temporada não é uma biblioteca. Caminhos locais não são gravados no extrato.

Se a consulta ao catálogo falhar, a sincronização poderá ser repetida com o marcador anterior. Se uma resposta válida não permitir identificar a biblioteca exigida, a reprodução fica sem XP com motivo próprio. Uma biblioteca excluída por regra recebe outro motivo.

### Missões e avisos

A ativação registra `XP_MISSIONS_SINCE`. Só reproduções elegíveis e medidas contam para as missões. O progresso usa o extrato persistente. A semana começa na segunda-feira local. Altere `XP_GOAL_*` e `XP_REWARD_*` pela interface. Zero desliga uma missão. O prêmio é único por missão e período ou sequência. A aplicação do teto pode reduzir o valor pago.

| Período | Metas iniciais e XP concedido |
| --- | --- |
| Dia | 30 min dão 15 XP, 1 episódio dá 10 XP e 1 filme dá 25 XP |
| Semana | 90 min dão 100 XP, 3 filmes dão 150 XP, 10 episódios dão 100 XP e 5 dias ativos dão 150 XP |
| Mês | 1 temporada completa dá 250 XP, 15 filmes dão 300 XP e 20 dias ativos dão 400 XP |
| Sequência | 7 dias seguidos dão 150 XP e 30 dias dão 500 XP |

A janela `XP_LOOKBACK_HOURS` limita a consulta à fonte. A recuperação de missões usa o extrato, inclusive os dias anteriores a essa janela. A primeira conferência após a atualização verifica também as reproduções que já estavam marcadas como elegíveis. Só é possível recuperar o que a fonte devolveu ou o painel registrou.

O painel mantém em `XP_MISSION_HISTORY` as mudanças de regras feitas nas configurações. Não pontuam períodos anteriores à ativação nem reproduções durante a desativação. A meta e o prêmio são os vigentes no início do dia, semana, mês ou sequência, ou na primeira ativação dentro do período. Os tetos seguem a regra vigente no instante da meta. A identidade da missão e a data inicial do período impedem um segundo pagamento por mudança de versão. Para datas anteriores ao primeiro registro de versões, o painel dispõe apenas da configuração vigente na atualização e das evidências do extrato. Faça alterações pela interface para preservar esse histórico.

A leitura ocorre em lotes de 500 lançamentos e mantém os contadores dos períodos correntes. O marcador `xp_accounts.missions_through` só avança com a confirmação do saldo. Uma falha desfaz a transação do perfil. A próxima sincronização retoma a partir da última confirmação e considera também registros atrasados anteriores ao marcador. Um prêmio segue a temporada do instante da meta. Depois do fechamento definitivo, só altera o vitalício. Missões de dias anteriores não geram avisos individuais.

A meta semanal de tempo usa `XP_GOAL_W_TIME`. Esta versão do ranking de tempo não possui um campo de meta semanal compartilhável.

Em **Notificações de XP**, escolha os canais interno, Telegram, WhatsApp e Web Push para cada evento. Por padrão só está ligado o aviso interno de nível permanente. As chaves seguem `XP_NOTIFY_<evento>_<canal>` e `XP_TEMPLATE_<evento>`. O painel lista as variáveis aceitas, como `{username}`, `{level_name}`, `{season_xp}` e `{xp_reward}`. Para enviar externamente, configure o respectivo canal no painel e vincule o destinatário.

Uma sincronização consolida as subidas em um aviso por tabela. A primeira importação sem marcador, a migração e o recálculo não geram avisos de subida. Cada tarefa de entrega só fica visível após a confirmação do saldo. A fila identifica cada entrega por evento, conta e canal. O worker revisa o sistema, o canal e o destino antes do envio. Um canal desativado cancela a respectiva entrega ao processá-la. O aviso interno e sua confirmação são gravados juntos.

### Monitoramento do XP

Abra **Configurações → Gamificação → Sistema de XP e Níveis → Monitoramento do XP**. Pesquise pelo nome, filtre pelo estado ou ordene por saldo, sincronização e pendências. Os dados são locais. Cada página traz até 25 perfis. Os indicadores de atividade usam o calendário do painel, desconsideram saldos iniciais e ajustes e ficam em cache por até 20 segundos. **Atualizar** força nova leitura local. O acompanhamento automático consulta a cada 15 segundos enquanto há trabalho em andamento e a seção está visível.

- **Diagnóstico** mostra a última tentativa, o código de falha, os totais e o tempo da consulta. A última sincronização bem-sucedida aparece na tabela. A contagem de duplicados mede registros já vistos na última consulta de cada perfil. A reconsulta da janela costuma encontrar duplicados mesmo em uma operação saudável. Uma execução sem conclusão por duas horas aparece como interrompida.
- **Reprocessar pendências** agenda a sincronização individual. Uma sessão ativa ainda depende do encerramento na fonte. Uma conferência de temporada respeita o prazo já definido. Também há atalhos para extrato, ajustes justificados, simulação e recálculo. O próximo horário pode ficar vazio antes do primeiro lote com frequência personalizada em um worker sem agendador.
- **Entregas de XP para revisão** lista tentativas pendentes, falhas, cancelamentos e resultados indeterminados. A primeira tentativa é imediata no próximo ciclo do worker. Após falha confirmada, os intervalos padrão são 1, 5, 15 e 60 minutos. Para limites maiores, os intervalos seguintes dobram. Quando se esgota o limite, o administrador pode autorizar uma tentativa adicional ou cancelar. Cada ação exige confirmação e gera auditoria. Um canal entregue fica fora das novas tentativas.
- Após dez minutos sem confirmação de uma chamada externa, a entrega fica **indeterminada**. O mesmo vale para uma falha de comunicação com resultado desconhecido, para Push sem confirmação de nenhum aparelho e para tarefas da versão antiga interrompidas durante o envio. Consulte o provedor. O painel não repete esses envios, pois não há garantia de entrega única no provedor. O monitor não mostra o texto da mensagem, telefones, endereços de entrega nem respostas da API.

## Operação e integridade

- **Manutenção** permite sincronizar, simular e recalcular uma conta ou todas. Atualize o andamento para consultar o resultado. A sincronização pela página apenas enfileira trabalho, com intervalo mínimo de cinco minutos após sucesso. Tarefas de processamento interrompidas podem ser retomadas após duas horas. Uma falha em um perfil não desfaz os demais.
- Para ajustar, selecione uma conta, informe o valor inteiro com sinal e a justificativa e confirme. A justificativa aparece no extrato do usuário. Não inclua dados confidenciais. O débito não pode deixar o vitalício negativo. O saldo competitivo para em zero. É possível filtrar ajustes e exportar o extrato individual em CSV como administrador.
- **Simular recálculo** compara os saldos atuais com a soma do saldo de abertura, reproduções, prêmios e ajustes. **Recalcular saldos** grava o resultado com as frações originais. Nenhuma das ações consulta a fonte ou aplica preços de XP atuais a eventos antigos.
- Os rankings de XP ordenam o saldo exato, incluindo frações, em ordem decrescente. Em empate, usam o identificador de mídia normalizado em ordem textual crescente. Perfis privados ficam ocultos. O ranking usa a foto do servidor de mídia por meio do proxy autenticado do painel. O endereço temporário não expõe o ID da conta nem a URL original. Sem foto ou com falha de carregamento, aparece a inicial do nome. Os três primeiros são as posições 1 a 3. A classificação pública e o fechamento excluem os perfis privados antes de atribuir posições, medalhas e avisos. O XP pessoal e o extrato permanecem disponíveis. Quem estiver oculto no fechamento não entra depois naquele pódio. Se um participante público se ocultar posteriormente, a lista visível e a contagem são atualizadas sem lacunas. O resultado original fica preservado para auditoria. A mudança não redistribui recompensas nem reenvia avisos.

### Virada e classificação final

O calendário usa `TZ` e o banco armazena UTC. O processo líder confere o calendário após as migrations, antes de iniciar a fila do APScheduler. Isso evita perder a primeira execução quando o carregamento das tarefas persistidas demora. A conferência se repete a cada 15 minutos e nas operações de crédito. Cada período inclui o instante inicial e exclui o final.

1. **Ativa** (`active`). Na virada automática ou manual, o painel libera o saldo competitivo e sua fração para o novo ciclo, quando aplicável. Preserva o vitalício, o extrato do ciclo anterior e a tabela usada para seu nível final. Se o painel ficar desligado, o calendário recupera os períodos vencidos na partida.
2. **Em conferência** (`closing`). As reproduções das 23h59 permanecem no ciclo anterior mesmo quando chegam depois da meia-noite. A partir da meia-noite, a nova disputa já recebe XP. Uma missão utiliza o instante em que a meta foi atingida. O painel aguarda a tolerância contada desde o fim do período, depois reconsulta o histórico desde o início do ciclo para cada perfil local, inclusive os sem saldo. A consulta pode ser mais demorada que uma sincronização normal. Uma só leitura pode cobrir várias viradas. A confirmação fica na mesma transação do crédito.
3. **Encerrada** (`closed`). Sem pendências, o painel soma os lançamentos competitivos com frações, abertura, ajustes, bônus e missões. Grava nível, saldo, posição, participantes com XP e campo de recompensas. Os avisos de fim e posição só saem depois dessa consolidação. Não há prêmios financeiros. Eventos recebidos depois ainda podem pontuar no vitalício, mas o pódio é definitivo. Classificações encerradas antes da atualização não são reabertas.

Para cada temporada, a conferência compara o início mais antigo das sessões aplicáveis ao perfil com o fim em UTC. Uma sessão sem identificação ainda protege os marcadores de leitura de todas as contas. Se o início for conhecido e a temporada terminar à meia-noite, uma sessão iniciada às 00h00 ou às 00h15 permite concluir aquela temporada. Uma sessão iniciada às 23h59 mantém a pendência. Sem horário confiável, todos os fechamentos potencialmente afetados ficam protegidos.

Em **Manutenção**, atualize o andamento e use **Ver pendências** para conferir perfis, tentativas, sessões em andamento e próxima tentativa. O agendador reserva até 20 perfis por execução a cada 30 segundos. Se a fonte falhar, o processo parar ou uma sessão anterior ainda estiver ativa, a fila persiste e permite nova tentativa após 15 minutos. A conferência fica suspensa enquanto o XP estiver desligado. Nenhuma chamada externa mantém uma transação de escrita aberta.

**Forçar fechamento** congela o resultado disponível mesmo antes da tolerância ou com falhas. Só o administrador pode confirmar essa decisão. A tarefa verifica novamente a contagem de pendências. Se ela mudou, atualize a tela antes de tentar outra vez. O painel registra o pedido na auditoria e indica no histórico quantas pendências havia no fechamento forçado.

### Banco, histórico e limites das fontes

O painel usa SQLite em `config/app_data.db`. Após `82bc175fde24`, a revisão `182bb7ac39e1` cria `xp_accounts` e `xp_events`. A revisão `924cf02a1d71` acrescenta `xp_seasons` e `xp_results`. A revisão incremental `d38e9c610fb2` cria `xp_closing_sync` e acrescenta `final_sync_at`, `closing_levels` e `forced_pending` em `xp_seasons`. A revisão `6ba97fde20ac` acrescenta apenas a coluna opcional `missions_through` em `xp_accounts`. A revisão `efd78d21b513` cria `xp_sync_status` e `xp_deliveries` com seus índices. A migração não envia avisos nem altera a pontuação. O sistema conserva `xp`, `lifetime_xp`, `xp_last_sync_at`, conquistas e configurações anteriores. Não há reconstrução de sessões antigas. Cada perfil com saldo recebe um único lançamento de abertura, com valores vitalício e sazonal independentes. Sem marcador anterior, o instante da migração delimita um saldo preexistente. Sem saldo nem marcador, a primeira sincronização importa o histórico disponível. O primeiro ciclo recebe o saldo sazonal anterior, pois o painel antigo não guardava a classificação de cada período.

Um XP equivale a 60.000.000 unidades. Cada segundo gera a taxa por minuto multiplicada por 1.000.000. O banco guarda os restos vitalício e competitivo independentemente. A consulta externa termina antes da transação de escrita. Uma base temporária em disco ordena as páginas por instante e chave e detecta sobreposição. No SQLite, `BEGIN IMMEDIATE` serializa a leitura e a escrita dos saldos entre processos. A transação por conta inclui extrato, saldos, marcador e tarefas de aviso. O par `(media_user_id, event_id)` é único. Os eventos permanecem durante a vida do perfil para permitir deduplicação e recálculo. A exclusão definitiva do perfil segue as chaves estrangeiras do painel. Planeje armazenamento para o extrato e espaço temporário para o maior histórico individual.

- **Tautulli** usa páginas de 500 registros sem agrupamento, data crescente, duração informada já descontando pausas e percentual conhecido. XP e conquistas pedem `include_activity=0`. Para registros finalizados, usam `started` válido ou, na falta dele, `date` confiável. Esse horário ordena o extrato e define a temporada. A chave do evento continua baseada nos campos originais. Uma resposta truncada preserva o marcador. Um horário explicitamente inválido sem alternativa aparece como **Falha definitiva** no monitor e exige correção na fonte. A leitura regular pode recuperar o evento corrigido. Antes da leitura, `get_activity` identifica o início da sessão mais antiga em andamento para preservar a janela, mesmo em sessões longas. Linhas em reprodução, pausadas ou carregando ainda contam para a paginação bruta, mas ficam sem lançamento até a conclusão. Mudança na contagem, página incompleta diante de `recordsFiltered`, repetição, erro e conteúdo inválido interrompem o lote. Sem total, uma página curta encerra a consulta. A API pode omitir registros sem sinalizar a omissão.
- **Plex nativo** informa o que foi marcado como visto. A duração do item é estimada. A paginação usa a quantidade bruta e filtra por data antes de consultar metadados. Um item removido gera um registro ignorado com motivo no extrato, sem duração inventada ou crédito. Uma falha de comunicação, resposta inválida ou item presente sem duração interrompe a sincronização e preserva o marcador para nova tentativa. O histórico de Plex não confirma se uma série terminou.
- **Jellyfin** usa Playback Reporting quando detectado, com duração registrada. Uma falha de detecção interrompe o lote. Sem o plugin, só há a última visualização de cada item e a duração estimada. O novo modelo dispensa bônus de conclusão e missões em estimativas. O modelo legado conserva a pontuação por item dado como visto.
- **Identidade** usa o identificador da fonte e o da linha quando disponíveis. No Playback Reporting combina `rowid`, conteúdo e data para lidar com reutilização de números. No Plex sem `historyKey`, a chave usa conteúdo, tipo, instante e `deviceID`. Mudar o nome do aparelho não gera novo crédito. Em instalações de teste anteriores a essa correção, não há como recuperar o aparelho do hash antigo. Se já existir uma entrada antiga do mesmo perfil, conteúdo, tipo e segundo, prevalece o lançamento anterior. Nas demais fontes a alternativa é o SHA-256 de fonte, conteúdo, tipo, instante, início, reprodutor, plataforma e sessão. Registros indistinguíveis sem ID não podem ser separados com segurança. O catálogo de episódios só prova o que o servidor lista e precisa estar completo na consulta. Bibliotecas ou pausas ausentes na fonte não podem ser inferidas.
- **Atrasos e troca de fonte** usam reconsulta por data com margem de um dia para diferenças de fuso e filtros exclusivos. As chaves impedem o crédito repetido. Ao trocar a fonte, o último marcador bem-sucedido delimita o histórico já contabilizado. Itens anteriores a essa fronteira ou fora da janela podem faltar. Amplie a janela antes de sincronizar atrasos conhecidos. Se a fronteira já impedir a recuperação, confira a fonte e use um ajuste justificado. Fontes diferentes podem atribuir instantes distintos à mesma sessão.

## Atualização por Docker Compose

O exemplo pressupõe o serviço e os volumes do [README](../README.md), com `./config` e `./certs`. Adapte os caminhos e salve também arquivos de ambiente externos e demais volumes da sua instalação. Faça o build a partir do código desta branch em um diretório de código separado dos dados. Use uma etiqueta local até haver uma imagem publicada que contenha essas migrations.

```bash
docker build -t painel-plex:xp .
```

No diretório da instalação, guarde a imagem anterior e pare todos os processos que gravam nos volumes antes de copiar os arquivos. Use um caminho de backup fora do contexto de build. Confira o arquivo e mantenha uma cópia protegida fora do servidor. Ele contém credenciais, certificados e histórico privado.

```bash
umask 077
anterior=$(docker inspect --format '{{.Image}}' "$(docker compose ps -q painel-plex)")
docker image tag "$anterior" painel-plex:pre-xp
docker compose stop painel-plex
backup="../painel-antes-xp-$(date +%Y%m%d-%H%M%S).tar.gz"
tar -czf "$backup" config certs docker-compose.yml
tar -tzf "$backup" >/dev/null
sha256sum "$backup" > "$backup.sha256"
echo "$backup"
```

Se uma etapa falhar, interrompa a atualização. A pasta completa inclui `config.json`, `app_data.db`, `scheduler_jobs.db` e eventuais arquivos auxiliares do SQLite. Com a cópia verificada, crie o arquivo de sobreposição e inicie uma única instância. No Docker, o comando de entrada executa `flask db upgrade` antes de iniciar o Gunicorn. Na execução direta, `python run.py` também aguarda o sucesso da migração. O agendador só inicia no servidor configurado ou ao concluir o assistente.

```bash
cat > compose.xp.yml <<'YAML'
services:
  painel-plex:
    image: painel-plex:xp
YAML
docker compose -f docker-compose.yml -f compose.xp.yml up -d --no-deps --pull never painel-plex
docker compose -f docker-compose.yml -f compose.xp.yml logs --tail=100 painel-plex
docker compose -f docker-compose.yml -f compose.xp.yml exec -T painel-plex python - <<'PY'
import sqlite3
db = sqlite3.connect("file:/app/config/app_data.db?mode=ro", uri=True)
print(db.execute("SELECT version_num FROM alembic_version").fetchall())
print(db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'xp_*' ORDER BY name").fetchall())
print(db.execute("PRAGMA quick_check").fetchall())
print(db.execute("SELECT count(*) FROM xp_events WHERE event_type='opening'").fetchone())
PY
```

Espere a revisão `efd78d21b513` nesta versão e o resultado `ok`. Compare alguns saldos com a cópia anterior e simule o recálculo. Verifique as tarefas antes de ativar as opções novas. Continue usando os dois arquivos de Compose ou atualize a imagem no arquivo principal após a validação.

### Erro de calendário durante a atualização

Se o log mostrar `no such table: xp_seasons` durante uma atualização, o calendário pode ter consultado a tabela antes de o Alembic criá-la. A consulta que falhou não altera saldos. Verifique o resultado da migração com os comandos acima. As sete tabelas esperadas são `xp_accounts`, `xp_closing_sync`, `xp_events`, `xp_results`, `xp_seasons`, `xp_sync_status` e `xp_deliveries`.

Se a revisão estiver correta, as tabelas existirem e o erro não se repetir no servidor, não é preciso recalcular XP nem restaurar o backup. Se faltar uma tabela ou o erro voltar, confira o volume montado em `/app/config` e o primeiro erro do Alembic nos logs de inicialização. Preserve uma cópia dos dados antes de intervir. Não crie tabelas à mão nem altere a revisão registrada pelo Alembic.

### Recuperação

O downgrade automático das revisões de XP é bloqueado para proteger o extrato. Restaure o conjunto consistente da imagem e dos volumes anteriores. As gravações posteriores ao backup ficarão na pasta separada. Verifique essas diferenças antes de retomar a operação. Substitua a variável `backup` pelo caminho salvo se tiver aberto outro terminal.

```bash
sha256sum -c "$backup.sha256"
docker compose -f docker-compose.yml -f compose.xp.yml stop painel-plex
resgate="../painel-pos-xp-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$resgate"
mv config certs docker-compose.yml "$resgate/"
tar -xzf "$backup"
cat > compose.anterior.yml <<'YAML'
services:
  painel-plex:
    image: painel-plex:pre-xp
YAML
docker compose -f docker-compose.yml -f compose.anterior.yml up -d --no-deps --pull never painel-plex
docker compose -f docker-compose.yml -f compose.anterior.yml logs --tail=100 painel-plex
```

Confira o acesso, as configurações e os saldos antes de reabrir o painel. Nunca misture arquivos WAL de instalações diferentes ou descarte os volumes durante essa operação.

## Verificação em Chromium

No ambiente de desenvolvimento Linux, use um ambiente virtual e instale as dependências de teste. O job **XP em Chromium** utiliza Ubuntu 24.04, banco isolado e dados fictícios. Ele falha se a suíte não encontrar casos ou se algum deles for ignorado. O artefato `xp-telas` reúne capturas por sete dias. Em caso de falha no navegador, `xp-chromium` guarda as capturas e os traces disponíveis por três dias.

```bash
python -m pip install -r requirements-browser.txt
export PLAYWRIGHT_BROWSERS_PATH="$(pwd)/../playwright-browsers"
python -m playwright install --with-deps chromium
npm ci
npm run lint
npm run build
PAINEL_EXIGE_NAVEGADOR=1 python -m pytest -q tests/test_xp_browser.py
```
