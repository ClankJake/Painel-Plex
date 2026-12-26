# Envio em massa

No dashboard administrativo, escreva a mensagem, escolha os canais e o público e use **Revisar envio**. As estimativas contam pessoas por canal. Quem tem três aparelhos Push conta uma vez nesse canal. A seleção de todos os usuários e a desmarcação afetam somente os resultados visíveis da busca.

A prévia lê o diretório de mídia e os contatos, usa um perfil fictício e não chama os provedores de envio ou de pagamento. Variáveis ausentes ou desconhecidas permanecem literais. Confira os avisos antes de confirmar. Para enviar um link, use `{payment_link}` ou `{paymentlink}`. É preciso ter a URL pública configurada e um perfil com link de pagamento. O painel só renova a validade ou troca um token expirado na preparação do envio real.

## Acompanhamento

O histórico permite pesquisar a mensagem ou o ID, filtrar por data, situação ou canal e abrir os detalhes. Use **Acompanhar** para mudar a campanha em foco. Cada aba guarda o ID em andamento e consulta o servidor ao reconectar. A sala Socket.IO requer permissão administrativa. Quando o processo do socket difere do processo de envio, a consulta HTTP também recupera o progresso.

| Situação | Significado |
| --- | --- |
| Na fila | A campanha foi salva e aguarda aquisição. |
| Em andamento | Um processo assumiu a campanha. |
| Concluída | Todos os canais previstos para os elegíveis aceitaram a mensagem. |
| Parcial | Houve aceitação e também falha ou incerteza. |
| Falhou | A preparação falhou ou nenhum canal confirmou aceitação. |
| Cancelada | O operador interrompeu os próximos envios. Uma chamada em curso ainda pode terminar. |
| Interrompida | A execução deixou de atualizar o banco por mais de cinco minutos. |

**Aceitação pela API não comprova recebimento ou leitura.** Em Push, basta que um aparelho aceite. Na classificação por pessoa, um resultado incerto tem prioridade. A soma de aceitos em todos os canais, parciais, falhas e incertos corresponde aos processados. Os selecionados correspondem aos elegíveis mais os ignorados. Um cancelamento pode deixar parte dos elegíveis sem tentativa.

**Reenviar falhas** abre outra prévia, revalida os contatos e cria uma campanha vinculada. Somente as combinações de pessoa e canal com falha confirmada e ainda livres entram na seleção. Cada combinação é reservada na mesma transação da nova campanha. Se uma tentativa ainda não começou quando a campanha termina antecipadamente, a reserva volta a ficar disponível.

## Contrato administrativo

Todos os caminhos abaixo são relativos a `/api/system/bulk-notify`. Use a sessão de administrador e o CSRF do painel. Clientes antigos que faziam um único POST precisam incluir a etapa de confirmação.

1. `GET /contacts` informa canais, motivos de indisponibilidade, variáveis e usuários elegíveis.
2. `POST /preview` recebe `message` de até 8.000 caracteres, `target_audience` entre `active`, `blocked`, `all` e `specific`, e opcionalmente `channels` com nomes entre `whatsapp`, `telegram`, `discord`, `webhook` e `push`. Para `specific`, envie `user_ids` com até 20.000 IDs do servidor. Para reenviar, passe somente `parent_id`.
3. Após confirmação, faça POST no caminho base com os mesmos dados, a assinatura `confirmation` da prévia e a chave `idempotency_key` ou o cabeçalho `Idempotency-Key`. Use uma chave aleatória distinta por intenção. Em caso de resposta perdida, repita a mesma chave e o mesmo corpo. HTTP 202 informa que a campanha entrou na fila. HTTP 200 com o mesmo ID identifica uma repetição. Se o público ou os canais mudarem, revise a nova prévia antes de confirmar novamente. Uma chave reutilizada para outro corpo também resulta em HTTP 409.
4. `GET /<task_id>` consulta a situação. O GET no caminho base aceita `page` a partir de 1, `q`, `from` e `to` em AAAA-MM-DD, `channel` e `status`. Cada página contém até dez campanhas.
5. `POST /<task_id>/cancel` exige `{"confirm": true}`.

## Segurança e recuperação

O ID determinístico vincula administrador e chave à PK de `tasks`. A aquisição exige que um UPDATE de `pending` para `running` altere exatamente uma linha. A rota tenta iniciar o consumidor em segundo plano e o agendador recolhe pendências a cada 20 segundos. Cada processo admite até duas campanhas simultâneas e envia em sequência dentro de cada uma, respeitando `BULK_SEND_INTERVAL_SECONDS`.

Antes de chamar o provedor, o consumidor grava a combinação única de campanha, pessoa e canal como incerta. Só o proprietário ativo pode prosseguir. Uma queda entre o POST e a gravação da resposta deixa o resultado incerto. A reconciliação recompõe os totais pelo diário, encerra a campanha abandonada e não a executa novamente. Confira os registros do provedor antes de decidir sobre uma nova campanha manual.

O webhook recebe uma chave por campanha e destinatário. O suporte à idempotência varia entre provedores. Não há garantia de entrega exatamente uma vez na rede. Timeout de leitura, resposta inconclusiva, HTTP 5xx ou falha após aceitação de parte de uma mensagem dividida impedem reenvio automático. Para HTTP 429 ou timeout de conexão há até duas novas tentativas. Esperas solicitadas acima de 30 segundos suspendem o canal para as próximas chamadas da campanha durante a janela, sem bloquear os demais.

A limpeza diária remove a mensagem e o diário individual das novas campanhas encerradas há mais de 90 dias. Permanecem os totais, os dados administrativos e a identificação da solicitação. O reenvio depende do diário. As tarefas antigas continuam visíveis com os campos disponíveis. Não inclua credenciais, dados de cartão ou links privados no texto. A detecção de padrões de segredos não cobre todo conteúdo arbitrário.

## Atualização e reversão

1. Aguarde a conclusão dos envios existentes e pare todas as instâncias. Faça um backup consistente do banco e da configuração. Evite executar versões diferentes dos consumidores na mesma fila.
2. Atualize a imagem ou o código e os assets. No ambiente que usa `run.py`, a inicialização executa `flask db upgrade`. Nas instalações manuais, execute esse comando com a configuração da aplicação antes de subir os processos. A revisão `c731ba2de045` cria `bulk_campaigns`, `bulk_deliveries` e índices sem reconstruir `tasks`.
3. Confira a versão do banco, o histórico e a prévia antes de liberar novos envios.
4. Para voltar, conclua ou cancele todas as campanhas, aguarde a confirmação e pare os processos. Preserve uma cópia atual do banco. Com o código desta versão e a revisão indicada, `flask db downgrade b782a71cf104` remove **as duas tabelas novas e seus resultados detalhados**. Reinstale a versão anterior e seus assets. Para reversão integral, restaure um backup consistente após avaliar as alterações posteriores ao backup. Nunca restaure uma fila pendente sem conferir os envios já feitos.

## Capturas com dados simulados

| Desktop de 1.440 px | Celular de 390 px |
| --- | --- |
| ![Composição no tema claro](bulk-card-1440.png) | ![Composição no tema escuro](bulk-card-390.png) |
| ![Histórico no tema claro](bulk-history-1440.png) | ![Histórico no tema escuro](bulk-history-390.png) |

![Prévia protegida em 360 px](previa-360.png)
