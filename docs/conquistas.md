# Conquistas

A página de estatísticas e os perfis consultam as medalhas salvas. O filtro de dias só muda os indicadores visuais. Abrir um perfil também deixou de agendar a sincronização do XP. O nível mostrado usa o saldo vitalício confirmado.

## Regras de avaliação

- A janela padrão inclui hoje e os 29 dias anteriores no fuso do painel (`TZ`, por exemplo `America/Sao_Paulo`). O início é inclusivo e o fim é exclusivo. A semana começa na segunda-feira.
- Cada filme e episódio concluído conta uma vez por janela, pelo tipo e identificador de mídia. Décadas, diretores e lançamentos dependem também dos metadados correspondentes. Pioneiro usa a data de inclusão no servidor.
- A conclusão exige 85%. Se a duração total é conhecida, o tempo medido também precisa alcançar esse limite. A posição final permite unir trechos do conteúdo. Sem posição, só se somam durações da mesma reprodução identificada. Percentuais isolados nunca são somados.
- Coruja usa o início local da sessão, das 02h inclusive às 05h exclusive. Guerreiro de Fim de Semana exige pelo menos 55% do tempo elegível no sábado e no domingo. O tempo é dividido à meia-noite local. Ambas as categorias exigem sessões de pelo menos 15 minutos, descontadas as sobreposições.
- O nível permanente usa os níveis 2, 5 e 8 da tabela vitalícia. Quando uma categoria usa temporada, a avaliação respeita os limites persistidos do XP. Sem uma temporada aplicável, essa categoria aguarda.
- As medalhas são cumulativas. Ouro direto registra Bronze, Prata e Ouro e gera um aviso de Ouro por categoria. O aviso de nível continua a cargo do XP. Uma queda no progresso ou o encerramento da janela não remove medalhas. O mesmo identificador não volta a ser concedido em uma nova temporada.

## Configuração do P1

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

Por exemplo, `"ACHIEVEMENT_PERIODS": {"series_binger": "season", "night_owl": "week"}` usa a temporada para Rei das Séries e a semana para Coruja. As outras categorias de reprodução continuam na janela padrão. Seus identificadores são `movie_marathon`, `weekend_warrior`, `time_traveler`, `director_fan` e `pioneer`. A categoria `permanent` sempre acompanha o nível vitalício.

## Atualização e recuperação

Faça backup da base e execute `flask db upgrade` antes de iniciar o agendador. A revisão `b5e9af160c42` completa as medalhas antigas de forma silenciosa, sem alterar o XP ou as datas existentes. As novas medalhas inferiores herdam a data da superior. O campo `criteria` fica nulo para concessões históricas sem regra conhecida. Novos desbloqueios gravam a meta e o período usados.

O APScheduler executa `sync_achievements_job` mesmo com o XP desligado. A rotina prioriza novas atividades vistas pelo XP e compartilha a seleção da fonte, a paginação e a identificação de eventos. O primeiro lote lê a janela aplicável. Os seguintes retomam o marcador por perfil com 48 horas de sobreposição e revisam a janela mais ampla a cada 24 horas. A recuperação após uma parada inclui os períodos perdidos. Sessões ativas limitam o avanço do marcador. Falhas individuais têm uma nova tentativa ao fim do lote.

A tabela `achievement_plays` guarda evidências medidas. A tabela `achievement_states` guarda o marcador UTC e o progresso. As gravações do perfil, incluindo os avisos, são confirmadas juntas. A recuperação depende das linhas que o provedor ainda disponibiliza ou que o painel conseguiu registrar.

Plex nativo e Jellyfin sem Playback Reporting fornecem estimativas de tempo. Elas continuam nas estatísticas gerais e não comprovam uma reprodução para medalhas. Use Tautulli com Plex ou Playback Reporting com Jellyfin para medir as sessões. A consulta de detalhes indica `history_status` como `available`, `empty` ou `unavailable` e conserva as conquistas e o último progresso confirmado.
