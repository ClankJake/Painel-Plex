# Loja de XP

A loja começa desativada. O assinante troca saldo por dias de assinatura, uma tela temporária ou um cupom pessoal. O resgate preserva os pontos de progressão, o nível e o ranking. A área **Meus resgates** continua disponível se a loja for desativada e o sistema de XP permanecer ligado.

## Ativação

1. Faça um backup do diretório de configuração, incluindo os bancos do painel e do agendador. Pare os processos da versão antiga. Na instalação a partir do código, execute `flask db upgrade` e `npm run build`, depois reinicie o painel e confira o agendador.
2. Abra **Configurações → Gamificação → Sistema de XP e Níveis → Loja de XP**. Escolha quem pode resgatar, a conversão e os limites. Ative o XP e a loja e use **Salvar alterações**.
3. Use **Nova recompensa** para cadastrar os itens. Criar, editar, desativar ou arquivar um item tem efeito imediato. O arquivamento preserva o histórico. **Duplicar** abre uma cópia inativa sem estoque consumido ou histórico. Confira a prévia antes de salvar. O estoque total inclui unidades já entregues e reservadas. Deixe o campo vazio para estoque ilimitado ou use zero para esgotá-lo.
4. Em **Crédito inicial**, digite parte do nome, o login ou o ID exato. Selecione a conta sugerida com um clique ou use as setas e Enter. Confira o login e o ID antes de informar o valor inteiro e a justificativa. Editar a busca desfaz a seleção. Cada conta pode receber uma abertura. Reenviar os mesmos dados devolve sucesso sem repetir o crédito. Dados diferentes para a mesma conta geram conflito.
5. Em **Loja de XP → Notificações**, ajuste os canais e textos de conclusão, expiração, estorno e falha administrativa. Os avisos internos vêm ligados. Telegram, WhatsApp e Web Push podem ser habilitados separadamente e dependem da configuração e dos destinos disponíveis.

Em **Histórico de resgates**, escolha uma sugestão para ver apenas os resgates daquela conta ou digite parte do nome e clique em **Filtrar resgates** para incluir todas as correspondências. O histórico e as métricas usam o mesmo filtro.

A revisão `a47b820cd135`, posterior a `f62c97b1ae03`, acrescenta `reward_items`, `reward_redemptions`, `xp_store_entries` e `coupons.owner_id`. Os cupons anteriores continuam públicos. A migração não converte os saldos antigos. Para reverter a instalação, restaure o backup em conjunto com a versão anterior. O downgrade só é permitido se a loja estiver vazia e não houver cupons privados.

A revisão seguinte, `b724cf876e01`, adiciona `manual_review`, os campos de recuperação, a confirmação de entrega e a revisão de concorrência. O upgrade preserva histórico, chaves, cupons, pagamentos e extrato. Resgates antigos inconclusivos e prorrogações sem evidência suficiente de desbloqueio entram em revisão. Datas de entrega desconhecidas ficam vazias. Após o upgrade, confira `flask db current` e `flask db heads`, depois examine a fila de revisão antes de ativar novas ofertas.

A revisão incremental `c50ae81f94d2` amplia a restrição de estado para aceitar `closed`. As evidências usam o JSON existente do resgate. Nenhum registro anterior recebe uma entrega presumida. A migração não altera chaves, vencimentos, limites, pagamentos ou lançamentos. A reversão para `b724cf876e01` é recusada se houver decisões excepcionais que aquela versão não representa. Confira se `flask db heads` e `flask db current` mostram apenas `c50ae81f94d2`.

## Saldo e limites

A ativação pelo painel registra `XP_STORE_SINCE` em UTC. A conversão incide sobre novos eventos elegíveis a partir desse instante, após as proteções de XP. Ao reativar a loja, o painel renova esse marco. O padrão é 100%. São aceitos percentuais inteiros de 0 a 1.000. Zero pausa os créditos automáticos. Missões e sequências, conquistas e ajustes positivos têm opções próprias, inicialmente desligadas. Ajustes negativos da progressão não retiram saldo da loja.

O extrato é a fonte do saldo. Cada crédito identifica o evento original, com unicidade por usuário. Para reconstruir o valor de uma conta, some `100 * units + hundredths` em inteiros para todas as suas linhas e divida o total por `100 * 60_000_000` com divisão inteira. Esse é o total de pontos inteiros disponíveis. O restante continua no extrato. A manutenção de XP recalcula apenas a progressão. Se o acúmulo entre temporadas estiver desligado, o fechamento lança o inverso do saldo e das frações na mesma transação que encerra a disputa. Sessões de ciclos anteriores que chegam atrasadas não geram saldo no novo ciclo nesse modo.

| Regra | Aplicação |
| --- | --- |
| Mês calendário | Do primeiro dia à meia-noite até o início do mês seguinte no fuso do painel. Os limites de dias por pessoa e globais somam todos os itens de dias. Zero desativa cada limite. |
| Temporada | Usa o identificador da temporada ativa. Um item com cota sazonal exige uma temporada aberta. |
| Vitalício | Conta todos os resgates do item para a mesma conta. |
| Intervalo | Conta períodos de 24 horas desde o último resgate do item. Continua valendo na troca de mês ou temporada. |

Em **Minha conta → Loja de XP**, o indicador **XP debitado** soma os débitos de resgate e desconta todos os estornos. Inclui reservas e encerramentos sem devolução. **Extrato da loja** detalha data, origem, créditos, resgates, ajustes, estornos e encerramento de temporada. A administração mede **XP gasto** apenas nas entregas concluídas ou expiradas.

Uma recompensa expirada continua contando para as cotas. Um estorno libera a unidade e a cota. As datas da loja ficam em UTC. Só as contas ativas estão habilitadas por padrão. É possível habilitar assinaturas vencidas e testes separadamente. Bloqueios administrativos, contas removidas e convites pendentes impedem o resgate.

## Benefícios

| Tipo | Dados no catálogo | Comportamento |
| --- | --- | --- |
| `extra_days` | `{"days":3}`, de 1 a 365 dias | Exige vencimento válido. Soma dias a partir do vencimento ou de agora, o que for posterior. Compartilha a trava de acesso com a renovação. Registra o antes e o depois na auditoria e reagenda a expiração. Preserva plano, bibliotecas e permissões. Não cria pagamento nem receita. |
| `extra_screen_temp` | `{"hours":24}`, de 1 a 8.760 horas | Exige acesso vigente e limite base positivo. Soma uma tela ao plano atual. O plano ilimitado permanece ilimitado. O acúmulo vem desligado. O monitor verifica a validade a cada consulta, mesmo com o agendador parado. |
| `discount_coupon` | `{"percent":15,"validity_days":30}`, de 1 a 100% e de 1 a 365 dias | Emite um código aleatório exclusivo para uso único do titular. A validade limita novas cobranças. Um Pix já emitido dentro da validade pode ser confirmado depois dela. A confirmação verifica proprietário e uso na transação do pagamento. |

O titular recupera o código em **Minha conta → Loja de XP → Meus resgates**. O catálogo administrativo de cupons públicos não edita os cupons da loja. A cotação e a cobrança usam o plano contratado mesmo quando há uma tela temporária. Um Pix recebido com divergência de titularidade ou com cupom privado já comprometido fica na fila de revisão financeira, sem aplicação automática do benefício.

## Entrega e recuperação

O débito, a atualização do estoque, as condições do catálogo, a chave de idempotência e o recibo original pertencem à mesma transação. O SQLite reserva a escrita com `BEGIN IMMEDIATE` antes de consultar saldo, cota e estoque. As alterações locais do benefício usam um ponto de salvamento. Se essa etapa falhar, a loja desfaz o benefício e compensa o débito. Se o commit inteiro falhar, nada é confirmado.

| Estado | Significado e próximas transições |
| --- | --- |
| `pending` | Registro inicial. Segue para `processing` ou, se perder a execução, para `manual_review`. |
| `processing` | O saldo, a cota e a unidade já estão comprometidos. Segue para `completed`, `failed` ou `manual_review`. |
| `completed` | O benefício foi aplicado. A sincronização complementar pode continuar. Telas e cupons sem uso podem passar a `expired`. Só um cupom privado elegível pode passar diretamente a `refunded`. |
| `manual_review` | Suspende a automação e conserva as reservas. Um administrador pode retomar o processamento, confirmar uma entrega verificável, registrar a falha antes do estorno ou, em conflito inconclusivo documentado, decidir pelo encerramento excepcional. |
| `failed` | Falha de entrega. Segue para `refunded` se a compensação for segura ou para `manual_review` se houver dúvida. |
| `refunded` | Estado final com um lançamento de devolução e liberação do estoque e da cota. |
| `closed` | Encerrado após apuração inconclusiva. Estado final com histórico, débito, estoque consumido e cotas mantidos. Não certifica entrega, não gera benefício e não cria estorno. |
| `expired` | Fim da validade. Uma tela pode ainda precisar sincronizar o limite no servidor. O resgate continua contando para a cota. |

O processo com agendador consulta a fila a cada minuto. As instâncias do painel precisam compartilhar a pasta de configuração e suas travas. A reserva da tentativa e a gravação do resultado usam transações curtas separadas. A chamada externa acontece entre elas, sob a trava de acesso da conta. A revisão do registro impede gravar uma resposta sobre uma operação que já mudou.

Em **Recuperação de falhas**, configure os três limites. Os intervalos aumentam de 1 para 2, 4, 8 minutos e assim por diante até atingir o máximo configurado. O primeiro limite atingido interrompe as tentativas automáticas. As datas ficam em UTC no banco.

| Opção | Padrão | Faixa |
| --- | --- | --- |
| `XP_STORE_ATTEMPTS` | 8 tentativas | 1 a 50 |
| `XP_STORE_TIMEOUT_MINUTES` | 1.440 minutos | 1 a 10.080 |
| `XP_STORE_BACKOFF_MINUTES` | 60 minutos | 1 a 240 |

### O que conferir em cada benefício

- **Dias extras**. A loja soma os dias uma única vez e guarda o vencimento anterior, o novo, a tarefa de expiração e a necessidade original de desbloqueio. Para uma assinatura ativa, a prorrogação local entrega o benefício e a agenda pode sincronizar depois. Em uma conta bloqueada por vencimento, a confirmação exige acesso vigente, ausência do bloqueio local e verificação da conta. No Plex a loja atualiza a lista de usuários com acesso. No Jellyfin consulta a política de suspensão. A reativação usa a rotina de desbloqueio do painel, incluindo a fila de permissões do Seerr. A loja não recria usuários nem substitui convites pendentes.
- **Prazo ultrapassado**. Se o acesso continuou bloqueado e nenhuma reativação chegou a ser enviada, a compensação automática exige o mesmo vencimento, tarefa e bloqueio originais. Uma resposta perdida, um bloqueio posterior, troca de servidor, remoção da conta ou renovação posterior exige conferência. O painel preserva pagamentos e planos. Uma tarefa de expiração da loja que perdeu a titularidade do vencimento não altera o novo agendamento.
- **Telas**. O limite efetivo usa o plano atual mais os benefícios ativos. O plano ilimitado continua ilimitado. Quando a ausência do plugin está confirmada antes de qualquer envio, o monitor do painel impõe o limite. Havendo StreamLimiter, a loja guarda o limite absoluto pretendido antes da escrita e confere a composição do plano, os outros bônus e a tentativa gravada após uma resposta perdida. Uma confirmação tardia preserva a data da ativação comprovada ou, na retomada do mesmo envio, a data da primeira solicitação remota. Na expiração, o painel deixa de somar a tela mesmo se o servidor estiver fora do ar. A sincronização usa o plano vigente e preserva outras telas ativas.
- **Cupons**. O titular vê o código no comprovante e em **Meus resgates**. Um estorno exige cupom pessoal válido, ativo e sem uso, reserva ou pagamento ativo, em processamento ou concluído. A desativação ocorre na mesma transação que a devolução. O administrador consulta o estado de uso sem receber o código.

### Atendimento e intervenção

1. Em **Histórico de resgates**, filtre por **Exigem atenção**. O contador no cabeçalho abre o filtro de pendências. Há marcas para atrasos de uma hora e de 24 horas. Abra **Detalhes** e confira condições originais, datas, tentativas, estado da integração, linha do tempo, débito e eventual estorno. XP gasto e dias concedidos contam entregas concluídas ou já expiradas. O total do histórico administrativo inclui também operações pendentes e devolvidas.
2. Para interromper as tentativas, use **Encaminhar para revisão**. Verifique o servidor correto, o perfil, bloqueios, a agenda, renovações e pagamentos antes de intervir. **Reconciliar benefício** verifica a entrega sem reenviar a concessão. **Tentar sincronização novamente** permite uma nova execução com o estado atual da conta. O processo com agendador assume o reagendamento quando necessário.
3. Use **Confirmar resolução** apenas após conferir a entrega. A leitura do servidor e as condições locais precisam ser compatíveis. Após uma renovação, confirme que os dias originais foram incluídos. A confirmação preserva o vencimento atual. Um erro ao consultar o servidor não comprova ausência de uso.
4. Use **Estornar resgate** quando a ausência de entrega ou o cancelamento de um cupom puder ser comprovado. Justifique e confirme a ação, sem incluir segredos, endereços ou códigos. O servidor valida a revisão exibida e a disponibilidade da ação sob a trava da conta. Se o estado mudou, atualize os detalhes. Uma conta removida ou um caso legado sem provas suficientes exige apuração externa.
5. Confira o lançamento de devolução no extrato. Os eventos `redeem:<id>` e `refund:<id>` preservam o débito original e permitem reconstruir o saldo. A operação não altera XP vitalício, XP de temporada, nível nem ranking.

As notificações usam a fila de XP com identidade por resgate, evento e canal. A confirmação da entrega é o aviso de benefício aplicado. Expiração, revisão e devolução têm eventos próprios. O alerta de falha administrativa usa o sino do administrador e os destinos administrativos configurados. Cada canal funciona de forma independente. Uma falha no envio não desfaz o benefício. Os modelos aceitam `{reward_name}`, `{redemption_id}`, `{expires_at}` e `{xp_reward}`. Os códigos privados ficam fora das mensagens.

### Mudança de plano e bônus simultâneos

Confira o plano contratado no resgate, o limite efetivo anterior, os bônus ativos, o alvo enviado e a última leitura com a data de verificação. **Reconciliar benefício** consulta o servidor. Uma troca de plano (`PLAN_CHANGED`), de composição dos bônus (`SCREEN_LIMIT_CHANGED`) ou um limite remoto inesperado (`REMOTE_LIMIT_MISMATCH`) exige conferência. O alerta é mantido mesmo que o plano volte ao valor anterior depois do conflito.

Por exemplo, um plano de duas telas com um bônus solicitado tem alvo de três. Se o assinante passa a contratar três durante um timeout, a leitura de três é compatível com o próprio plano. Sem outros bônus, o novo alvo de uma tela ainda devida é quatro. A loja não modifica `screen_limit`. Para um plano ilimitado, não se aplica uma tela adicional.

* Se a tela já foi usada, registre a data de ativação comprovada. A confirmação mantém o prazo original. O painel sincroniza o limite do plano vigente e os demais bônus, mesmo que o prazo já tenha acabado.
* Se a ausência de entrega foi comprovada, registre essa conclusão. **Aplicar tela devida** exige que o servidor confirme o plano vigente mais os demais bônus. A aplicação usa o mesmo débito e define o limite absoluto, sem somar a recompensa duas vezes. **Estornar resgate** exige a mesma verificação em uma entrega incerta.
* Uma leitura inconclusiva ou uma divergência sem explicação mantém a revisão. Não use a leitura atual como substituta de registros históricos.

### Renovação e dias extras

A loja guarda separadamente vencimentos anterior e calculado, necessidade de desbloqueio, tentativa, data de desbloqueio, confirmação e decisão administrativa. Compare esses dados com alterações do perfil, bloqueios, créditos de indicação e pagamentos. O acesso atual, mesmo depois de um pagamento, não comprova o uso do prazo original. Esse é o motivo da correção da expectativa em `test_intervencao_depois_de_renovacao_exige_evidencia`.

| Evidência | Decisão |
| --- | --- |
| Reativação no prazo original e tarefa da loja ainda vigente | Verificar a conta e confirmar sem reaplicar os dias. Uma entrega histórica apurada conserva a data comprovada. |
| Renovação que incorporou o benefício | A renovação registra no mesmo commit sua origem, vínculo com o pagamento, base usada, vencimento final e projeção sem os dias. A confirmação exige vínculo concluído, vigência e tarefa correspondentes e vantagem preservada pelo cálculo. Nenhum novo dia é adicionado. |
| Renovação independente após o prazo original | A compensação preserva integralmente a assinatura paga. Havendo incerteza sobre o desbloqueio anterior, apure e registre a ausência de uso e a independência da renovação antes do estorno. |
| Mudança manual, indicação, incorporação parcial, dados divergentes ou vínculo ausente | Mantenha a revisão até haver comprovação. Um vencimento maior ou um usuário ativo não bastam. |
| Bloqueio administrativo posterior | O painel mantém o bloqueio. Não acione uma reativação para concluir a conferência. |

A loja acompanha a primeira alteração da prorrogação pendente. Novas alterações que desfaçam o vínculo entre tarefa, pagamento e vencimento exigem apuração. A consulta apresenta datas e situações dos pagamentos, sem compartilhar identificadores bancários.

### Evidência histórica e encerramento excepcional

1. Acesse **Detalhes**. Confira o indicador de registro legado, os dados ausentes, as condições originais, o extrato, a linha do tempo e os registros externos. Um legado incompleto (`LEGACY_INCOMPLETE`) não autoriza novo envio automático.
2. Use **Registrar evidência**. Selecione a conclusão, informe uma referência verificável, justifique e confirme. Para entrega comprovada informe também a data e hora original no fuso do navegador. Evite dados pessoais, segredos, links e códigos. Registrar a evidência não movimenta saldo.
3. Verifique os dados mais uma vez antes de confirmar, aplicar ou estornar. A revisão, a conta, o plano, os demais bônus, os pagamentos pertinentes e o servidor são conferidos novamente. Se mudarem, reabra os detalhes e refaça a conferência. Um reenvio idêntico pelo mesmo administrador não repete o efeito.
4. Em conflito realmente inconclusivo, é possível manter a revisão aberta. **Encerrar após apuração** só fica disponível após registrar a conclusão inconclusiva. A ação exige nova confirmação e justificativa. É definitiva e mantém o débito e as cotas. Não serve para conceder crédito ou declarar entrega. As duas intervenções guardam administrador, data e justificativa.

### Resposta perdida

O POST mantém o recibo original, inclusive um HTTP 202 depois que a entrega já terminou. O navegador guarda apenas a chave, o número do item, a versão e, quando conhecido, o número do resgate na sessão da aba, separados por conta. A consulta por cabeçalho é autenticada e somente leitura. Uma consulta sem resultado pode significar que o primeiro POST ainda não terminou. Erros temporários e expiração de sessão preservam a intenção. Após voltar a entrar com a mesma conta na mesma aba, use **Verificar resgate**. Se a operação continuar ausente em mais de uma consulta, **Reenviar o mesmo pedido** reutiliza a chave original.

O acompanhamento automático aguarda progressivamente até 30 segundos entre consultas, pausa na aba oculta e termina após oito consultas ou ao chegar a um resultado conclusivo para o assinante. Ao abrir a loja em outro dispositivo, aba ou sessão, o catálogo recupera todas as operações `pending`, `processing` e `manual_review` da conta. Uma consulta em lote acompanha os registros sem repetir o POST. O aviso de revisão informa que o pedido existe e o saldo permanece reservado. Use **Meus resgates → Atualizar resgates** para consultar o histórico novamente. Recompensas independentes permanecem disponíveis quando o pedido está identificado. Durante a recuperação, evite iniciar outro pedido em outra aba. Quando o navegador bloqueia o armazenamento da sessão, a intenção local sobrevive apenas enquanto a página estiver aberta. Os registros confirmados continuam no servidor.

## API e teste manual

Use uma sessão autenticada. Envie JSON nas escritas. Os históricos aceitam `page` a partir de 1, com 25 registros por página.

| Rota | Uso |
| --- | --- |
| `GET /api/xp/store` | Saldo, catálogo, prévias e motivos de indisponibilidade |
| `POST /api/xp/store/<id>/redeem` | Cabeçalho `Idempotency-Key` e corpo `{"version":1}` com a versão recebida no catálogo |
| `GET /api/xp/store/pending` | Identificador, tipo e estado das pendências do próprio assinante, sem chaves ou cupons |
| `GET /api/xp/store/status` | Cabeçalho `Idempotency-Key` original. Retorna `found=false` se a conta não possuir a operação ou `found=true` e `row` com o estado atual. |
| `GET /api/xp/store/redemptions/<id>` | Consultar o estado atual de um resgate do titular pelo número |
| `GET /api/xp/store/redemptions` e `GET /api/xp/store/entries` | Histórico e extrato do próprio titular |
| `GET` e `POST /api/admin/xp/store` | Listar e criar itens |
| `PUT` e `DELETE /api/admin/xp/store/<id>` | Enviar o cadastro completo ou arquivar |
| `GET /api/admin/xp/store/attention` | Total de pendências que exigem atenção, independente da página e dos filtros |
| `GET /api/admin/xp/store/users?q=ana` | Até dez sugestões de conta por nome, login ou ID exato |
| `POST /api/admin/xp/store/credit` | Abertura única com `user_id`, `amount` e `reason` |
| `GET /api/admin/xp/store/redemptions` | Métricas e histórico com filtros `user` (ID selecionado, tem prioridade), `q` (busca livre), `item`, `type`, `status`, `attention=1`, `start`, `end`. As datas usam AAAA-MM-DD e incluem o último dia. |
| `GET /api/admin/xp/store/redemptions/<id>` | Evidências, ações disponíveis, versão `revision`, linha do tempo e extrato |
| `POST /api/admin/xp/store/redemptions/<id>/actions` | Envie `revision`, o `context` recebido nas evidências e `action`. As ações `retry` e `verify` consultam ou sincronizam. Para `review`, `record`, `apply`, `resolve`, `refund` e `exception`, inclua `confirm=true` e `reason` com 6 a 240 caracteres. Para `record`, informe `reference` com 12 a 240 caracteres e `finding` entre `delivered`, `absent`, `independent` e `inconclusive`. Somente `delivered` exige `delivered_at` em ISO 8601. |

1. Em uma conta de teste com assinatura vigente e duas telas, credite 300 XP e cadastre os três tipos por 100 XP cada. Confira o saldo, o nível e o ranking antes de resgatar.
2. Abra um modal e edite o preço em outra sessão. A confirmação deve voltar com HTTP 409 e exigir nova conferência. Restaure o preço.
3. Resgate os dias e confira o vencimento, a auditoria e a ausência de receita. Reenvie o mesmo pedido com a mesma chave. O recibo e o saldo devem permanecer iguais.
4. Resgate a tela, confira o limite efetivo e altere o plano base. Ao expirar, deve restar o plano novo. Verifique o cupom em outra conta e confirme que a cotação é recusada.
5. Compare as métricas, o extrato e os avisos com o histórico do assinante. O XP de progressão e o ranking devem permanecer iguais.

Para a suíte automatizada, execute `pytest tests/test_xp_store.py tests/test_loja_recuperacao.py tests/test_loja_conflitos.py tests/test_esquema_migrado.py`. Para os testes visuais, use os pré-requisitos de [Chromium do projeto](xp-e-niveis.md#verificação-em-chromium) e execute `pytest tests/test_xp_store_browser.py`. Defina `XP_SCREENSHOTS` para guardar as capturas.
