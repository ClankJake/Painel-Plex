# Conquistas

A página de estatísticas e os perfis consultam as medalhas salvas. O filtro de dias só muda os indicadores visuais. Abrir um perfil também deixou de agendar a sincronização do XP. O nível mostrado usa o saldo vitalício confirmado.

## Regras de avaliação

- A janela padrão inclui hoje e os 29 dias anteriores no fuso do painel (`TZ`, por exemplo `America/Sao_Paulo`). O início é inclusivo e o fim é exclusivo. A semana começa na segunda-feira.
- Cada filme e episódio concluído conta uma vez por janela, pelo tipo e identificador de mídia. Décadas, diretores e lançamentos dependem também dos metadados correspondentes. Pioneiro considera o início da reprodução entre a inclusão no servidor e o fim da janela de 48 horas, inclusive. Reproduções anteriores à inclusão e datas ausentes ou inválidas não contam. A ordem entre espectadores é irrelevante.
- Viajante do Tempo considera anos de 1888 até o ano local da reprodução. Fã do Diretor normaliza Unicode, maiúsculas e espaços, descartando nomes inválidos e repetidos no mesmo filme. Cada diretor pode receber um crédito por filme.
- A conclusão exige 85%. Se a duração total é conhecida, o tempo medido também precisa alcançar esse limite. A posição final permite unir trechos do conteúdo. Sem posição, só se somam durações da mesma reprodução identificada. Percentuais isolados nunca são somados.
- Coruja usa o início local da sessão, das 02h inclusive às 05h exclusive. Guerreiro de Fim de Semana exige a porcentagem e o mínimo de horas da tabela abaixo, somando sábado e domingo. O tempo é dividido à meia-noite local. Ambas as categorias exigem sessões de pelo menos 15 minutos, descontadas as sobreposições.
- O nível permanente usa os níveis 2, 5 e 8 da tabela vitalícia. Quando uma categoria usa temporada, a avaliação respeita os limites persistidos do XP. Sem uma temporada aplicável, essa categoria aguarda.
- As medalhas são cumulativas. Ouro direto registra Bronze, Prata e Ouro e gera um aviso de Ouro por categoria. O aviso de nível continua a cargo do XP. Uma queda no progresso ou o encerramento da janela não remove medalhas. Por padrão cada medalha é permanente, inclusive na troca de temporada.

| Medalha | Tempo elegível no fim de semana | Mínimo no fim de semana | Recompensa padrão |
| --- | --- | --- | --- |
| Bronze | 55% | 3 h | 25 XP |
| Prata | 65% | 6 h | 75 XP |
| Ouro | 75% | 10 h | 150 XP |

## Configuração

Use o `config.json` do painel. Reinicie ao mudar o intervalo do agendador. As metas existentes de Bronze, Prata e Ouro mantêm as mesmas chaves.

| Chave | Padrão | Valores |
| --- | --- | --- |
| `ACHIEVEMENT_SYNC_MINUTES` | 30 | 1 a 1440 minutos |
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

Sem contas elegíveis o percentual é zero e a classificação é nula. Com o recurso desligado o mapa fica vazio.

Em `/api/statistics/achievements/preferences`, `GET` consulta as preferências da própria conta. `POST` aceita JSON com booleanos, por exemplo `{"internal": true, "whatsapp": false, "webhook": false}`. Os avisos agrupam medalhas da mesma categoria por execução e mostram apenas o XP efetivamente recebido. O link interno aponta para a medalha no perfil.

Os canais externos usam a fila persistente de XP e conferem de novo as preferências antes de enviar. O webhook configurado pelo administrador recebe o identificador da conta, a mensagem e uma chave de entrega, também enviada como `Idempotency-Key`. O destinatário deve deduplicar pela chave. Recusas permitem tentativas limitadas. Se a entrega ficou sem confirmação, o estado passa a `uncertain` e não ocorre reenvio automático.

## Atualização e recuperação

Faça backup da base e execute `flask db upgrade` antes de iniciar o agendador. A revisão `b5e9af160c42` completa as medalhas antigas de forma silenciosa, sem alterar o XP ou as datas existentes. As novas medalhas inferiores herdam a data da superior. O campo `criteria` fica nulo para concessões históricas sem regra conhecida. Novos desbloqueios gravam a meta e o período usados.

A revisão seguinte, `c6a12fa91d30`, troca a unicidade antiga por conta, medalha e escopo. Preserva registros duplicados de nomes anteriores sob escopos históricos, completa lacunas sem pagamento, registra a origem e permite vincular o evento de XP. Também adiciona preferências, identificação do servidor, índices e a tabela `achievement_metadata`. A reversão exige restaurar o backup.

O APScheduler executa `sync_achievements_job` mesmo com o XP desligado. A rotina prioriza novas atividades vistas pelo XP e compartilha a seleção da fonte, a paginação e a identificação de eventos. O primeiro lote lê a janela aplicável. Os seguintes retomam o marcador por perfil com 48 horas de sobreposição e revisam a janela mais ampla a cada 24 horas. A recuperação após uma parada inclui os períodos perdidos. Sessões ativas limitam o avanço do marcador. Falhas individuais têm uma nova tentativa ao fim do lote.

O histórico é lido em páginas de até 500 linhas, validadas em um banco temporário antes da transação principal. A gravação usa blocos de 400 evidências. Com Tautulli, os metadados dos conteúdos assistidos vêm do Plex em blocos de até 100 IDs. O Playback Reporting usa o Jellyfin em blocos de até 200. O índice compartilhado guarda só metadados necessários por servidor e conteúdo, com validade de 24 horas ou 15 minutos se faltar a data de inclusão. A consulta independe do tamanho da lista de lançamentos.

O identificador do servidor deriva do tipo e endereço configurados. Se o endereço mudar, a sincronização de perfis já vinculados ao endereço antigo fica suspensa para evitar cruzar históricos. Confirme a identidade do servidor antes de migrar os vínculos.

A tabela `achievement_plays` guarda evidências medidas. A tabela `achievement_states` guarda o marcador UTC e o progresso. As gravações do perfil, incluindo os avisos, são confirmadas juntas. A recuperação depende das linhas que o provedor ainda disponibiliza ou que o painel conseguiu registrar.

Plex nativo e Jellyfin sem Playback Reporting fornecem estimativas de tempo. Elas continuam nas estatísticas gerais e não comprovam uma reprodução para medalhas. Use Tautulli com Plex ou Playback Reporting com Jellyfin para medir as sessões. A consulta de detalhes indica `history_status` como `available`, `empty` ou `unavailable` e conserva as conquistas e o último progresso confirmado.
