# Envio em massa

No dashboard, escreva o aviso e abra **Canais de envio** para conferir as opções. **Atualizar canais** preserva o rascunho e as seleções ainda válidas. Um canal que acabou de ficar disponível precisa ser marcado manualmente. Escolha o público e use **Revisar envio** antes de confirmar.

**Placeholders** permite pesquisar pelo nome, descrição, categoria ou exemplo. **Inserir** substitui só a seleção ou insere no cursor, respeitando o limite de 8.000 caracteres. **Copiar** mantém o seletor aberto. Os exemplos e as restrições vêm de `privacidade.py`. Os dois nomes de cada par são equivalentes, tanto para `{plan_name}` e `{planname}` quanto para `{payment_link}` e `{paymentlink}`.

Na seleção de pessoas, marcar ou desmarcar todos afeta apenas o resultado da pesquisa. Cada pessoa aparece uma vez por canal, mesmo com vários aparelhos Push.

## Antes de enviar

Leia os exemplos fictícios, os avisos e as estimativas por canal. A prévia pode consultar o diretório de mídia. Ela não aciona os provedores de envio, renova tokens ou gera cobranças. O tempo estimado soma o intervalo configurado entre pessoas e uma margem de 0,2 s por mensagem, incluindo as partes estimadas do Telegram. Latência, fila e pausas dos provedores podem alterar esse tempo.

### Teste administrativo

**Enviar mensagem de teste** abre uma seleção independente, mesmo se o diretório de mídia estiver indisponível. Escolha um ou mais canais, confira a prévia e os destinos mascarados e confirme. Nenhum canal começa marcado. O painel preserva a mensagem original e ignora o público da campanha. Os marcadores usam dados fictícios, inclusive o link em `example.org`. O teste não renova tokens nem cria cobranças. Há um limite adicional de três solicitações por minuto.

| Canal | Destino do teste |
| --- | --- |
| WhatsApp | Um telefone informado no modal e validado como no boletim semanal. A fila guarda o número cifrado até encerrar a tarefa. |
| Telegram | Apenas o Chat ID de Administração privado, numérico e positivo. Outros canais funcionam sem Telegram. |
| Discord | Webhook compartilhado configurado. O painel neutraliza menções e desativa o processamento de menções. |
| Webhook | Destino compartilhado configurado, com um único campo de texto `text`, `content` ou `message`. O modo individual não possui um contato administrativo autorizado para teste. |
| Web Push | Um dispositivo escolhido entre as inscrições do administrador, identificadas por número. Se não houver opção, ative as notificações desse navegador com a sessão administrativa. |

Discord e Webhook exigem confirmação adicional. O POST de teste chega ao serviço configurado. Confirme somente se a integração de destino for exclusiva para mensagens e não acionar cobranças ou mudanças em contas. O sistema não consegue controlar o processamento externo. Os resultados por canal distinguem aceitação, falha, incerteza e ausência de tentativa. Um teste não permite reenvio ou continuação pelo histórico.

### Diagnóstico de Web Push

O catálogo confere o estado de `PUSH_ENABLED` e o par VAPID da configuração atual, inclusive após uma gravação em outro processo. Se faltarem chaves, verifique o salvamento das configurações e o arranque. Preserve a chave privada nas restaurações. A consulta não gera chaves. O assunto usa `PUSH_VAPID_SUBJECT` ou a origem pública válida e o padrão do painel. Modelos vazios usam os padrões de título e corpo. O corpo precisa incluir `{message}`.

O canal pode estar operacional sem nenhuma inscrição. As contagens separam usuários e aparelhos válidos no diretório atual. Um perfil complementar ausente não exclui uma inscrição. Perfis vinculados a outro tipo de servidor e aparelhos administrativos ficam fora do público comum. O ID é normalizado como texto. A prévia avalia a seleção específica e impede a confirmação quando não há destinos elegíveis. Inscrições expiradas são removidas somente se ainda pertencerem ao titular e mantiverem a chave de autenticação.

### Privacidade

| Canal | Regra para dados individuais |
| --- | --- |
| Discord | O webhook publica em um canal compartilhado. Somente a menção técnica `<@{discord_user_id}>` ou `<@!{discord_user_id}>` no campo `content` do modelo pode usar esse ID. |
| Webhook | Compartilhado por padrão. Para um gateway individual confiável, confirme a finalidade na seção de comunicação das configurações. O modelo também precisa de telefone, ID de mídia ou ID do Telegram para o encaminhamento. Um campo de telefone sozinho não autoriza o envio de dados pessoais. |
| Telegram | Exige um chat privado numérico. O vínculo de convite `telegram_id` é gravado no campo histórico `telegram_user`. O marcador `{telegram_id}` usa o ID. `{telegram_user}` usa o nome do Telegram se disponível, senão o ID do vínculo. |
| WhatsApp | Exige telefone individual válido. Um provedor personalizado precisa encaminhar para o telefone individual. Confira a finalidade do gateway e do modelo. |
| Web Push | Um título ou corpo com dados privados gera uma prévia resumida que requer confirmação. A tela bloqueada mostra o aviso genérico e o toque abre a conta autenticada. O texto privado não é publicado em uma caixa de entrada pelo envio em massa. |

São públicos `{greeting}`, `{server_name}` e `{date_time}`. Nome, username, e-mail, telefone e demais identificadores são pessoais. Preço, plano, vencimento, dias restantes e links individuais de pagamento são privados. As regras abrangem tanto o texto quanto os modelos configurados. O sistema não consegue verificar como um serviço externo encaminha uma mensagem depois que a recebe. Não inclua dados pessoais, senhas, links individuais ou credenciais como texto fixo.

Variáveis desconhecidas bloqueiam o envio. Na ausência do nome, usa-se o username. Uma combinação de pessoa e canal que não tenha os dados exigidos é excluída da prévia. Uma pessoa pode permanecer elegível em outro canal. Os números de incompatibilidades podem, por isso, se sobrepor. Corrija os dados ou escolha **Confirmar apenas os envios exibidos**. Mudanças nos destinos, modelos ou dados relevantes exigem nova conferência.

Para pagamentos, use `{payment_link}` ou `{paymentlink}`. É preciso ter uma URL pública válida e um perfil com link. Somente a preparação real dos canais que usam o link renova a validade ou troca um token expirado. Não havendo preço ou data, o painel não inventa valores.

### Como conferir um gateway individual

Em **Configurações**, abra a seção de comunicação do envio em massa. Confirme a finalidade individual do webhook somente se o serviço realmente encaminha para uma única conta. O painel recusa os webhooks conhecidos de Slack e Discord nessa modalidade. Para avisos públicos em um canal compartilhado, deixe a opção desmarcada e use um modelo sem dados privados, como `{"text":"{message}"}`.

| Integração | Modelo de exemplo | Campo de destino |
| --- | --- | --- |
| Webhook por telefone | `{"phone":"{phone_number}@s.whatsapp.net","message":"{message}"}` | `phone` |
| Webhook por conversa Telegram | `{"recipient":{"id":"{telegram_id}"},"text":"{message}"}` | `recipient.id` |
| Webhook por usuário de mídia | `{"conta":{"codigo":"{media_user_id}"},"text":"{message}"}` | `conta.codigo` |
| WhatsApp personalizado | `{"dest":{"tel":"{phone}@c.us"},"text":"{message}"}` | `dest.tel` |

- Use **Campo de destino do webhook individual** (`BULK_WEBHOOK_DESTINATION_PATH`) ou **Campo de destino do WhatsApp personalizado** (`BULK_WHATSAPP_DESTINATION_PATH`). Separe até oito nomes de campo por pontos. Não use índices de lista. O caminho vazio detecta um campo único na raiz entre `phone`, `number`, `id`, `to`, `chatId`, `chat_id`, `recipient`, `jid`, `destination` ou o caminho `recipient.id`.
- Use o marcador inteiro. Telefones aceitam também os sufixos `@s.whatsapp.net` e `@c.us`. Para WhatsApp personalizado, use `{phone}` no JSON da API. O texto administrativo continua usando `{phone_number}`.
- Um identificador nos metadados não comprova o destino. A validação recusa chaves duplicadas, encaminhamento fixo, campos concorrentes conhecidos e listas de destinatários. Antes do POST, o painel compara o valor final ao contato autorizado. Confirme o contrato do serviço externo, pois ele pode ignorar o campo ou redistribuir a mensagem.

## Acompanhamento e recuperação

Abra **Histórico de envios** no cabeçalho do card. A janela fica centralizada na tela. Role a lista para chegar à paginação ou voltar aos filtros. O título e os botões **Atualizar** e **Fechar** permanecem visíveis. O histórico carrega sob demanda, mantém filtros e página ao voltar dos detalhes e permite atualizar manualmente. **Acompanhar** fecha o modal e volta ao progresso. O botão de cancelamento fica disponível na fila ou em andamento até a solicitação de cancelamento. O percentual mede processamento. Apenas o estado do servidor encerra o acompanhamento. Um sucesso se recolhe após cinco segundos. Nos demais desfechos, veja os detalhes ou dispense o resumo.

O histórico aceita busca, período, situação e canal. Abra uma campanha para consultar totais, horários e duração. Expanda **Resultados individuais** para pesquisar ou filtrar o diário, em páginas de 15. Os contadores aplicam filtros de situação. **Limpar filtros** recupera a listagem completa. O nome vem do perfil disponível. Ausências, registros antigos e contatos protegidos podem aparecer sem identificação. Os motivos são categorias sanitizadas, sem respostas externas.

| Situação | Interpretação |
| --- | --- |
| Na fila | Aguardando vaga ou horário do provedor. O painel mostra o canal limitado e a contagem regressiva. |
| Em andamento | Um processo adquiriu a campanha. |
| Concluída | Todos os canais previstos aceitaram as mensagens para os elegíveis. |
| Parcial | Houve aceitação e também falha ou incerteza. |
| Falhou | A preparação falhou ou nenhum canal confirmou aceitação. |
| Cancelada | O administrador interrompeu os próximos envios. Uma chamada em andamento ainda pode terminar. |
| Interrompida | A execução perdeu a posse ou não pôde continuar com o contexto confirmado. |

**Aceitação pela API não comprova entrega nem leitura.** No Push, basta a aceitação em um aparelho. Para cada pessoa, qualquer incerteza tem prioridade na classificação. Os processados somam aceitos integralmente, parciais, falhas totais e incertos. Uma campanha interrompida pode ter elegíveis sem tentativa.

- **Reenviar falhas** oferece apenas pares de pessoa e canal com falha confirmada e livres de outra reserva.
- **Continuar envios não iniciados** exige uma campanha cancelada ou interrompida e um plano retido. Só aceita pares originais sem registro de tentativa. Não adiciona novos usuários. O painel exclui os destinos alterados e exige confirmação da seleção reduzida. Se todos mudaram, crie outra campanha. Campanhas sem plano não oferecem essa ação.
- Ambas exigem prévia e confirmação, revalidam os canais e criam campanhas filhas. A reserva é transacional. Se uma filha for cancelada, seus pares sem tentativa podem ser continuados a partir dela. A campanha original não libera uma segunda continuação dos mesmos pares.

Cada par autorizado recebe uma assinatura HMAC versionada (`v3:`) no campo existente. Ela vincula usuário, servidor, canal e rota efetiva, incluindo campo, endpoint, provedor, instância, conversa, menção ou chaves da inscrição Push conforme o canal. O diário não guarda o contato para fazer essa comparação. Em reenvios e continuações, confira **Destinos alterados**. O total conta pares de usuário e canal, inclusive removidos ou sem assinatura verificável. Só uma nova campanha pode autorizar outro destino.

O painel usa o fuso configurado por `TZ`. Ao retomar após um limite do provedor, ele recalcula `{days_left}`, `{greeting}` e `{date_time}`. Por exemplo, se faltavam três dias às 23h59, faltam dois à 0h03. Um prazo negativo fica indisponível. Mudanças reais no vencimento, plano, preço ou pagamentos de uma campanha financeira impedem o reaproveitamento automático da confirmação. Confira o histórico antes de preparar outra seleção. Uma chamada já iniciada pode finalizar mesmo se os dados mudarem depois da reserva.

O consumidor grava a tentativa antes da rede. Se cair sem registrar a resposta, a tentativa passa a incerta. O agendador reconcilia o diário após cinco minutos sem heartbeat. A aceitação de uma parte do Telegram seguida por falha também impede repetição integral. O webhook recebe uma chave por campanha e pessoa, mas nem todo serviço oferece idempotência. Confira o provedor antes de qualquer nova campanha manual para resultados incertos.

### Limites e desempenho

- As configurações permitem de uma a oito campanhas simultâneas no servidor, com padrão de duas. A aquisição condicional de `tasks`, a vaga única no banco, a ordem da fila e a posse por execução coordenam os processos. Cada canal tem uma reserva compartilhada entre os processos.
- O intervalo entre pessoas é configurável. Há de uma a cinco tentativas seguras por envio, com padrão de três. HTTP 429 respeita segundos ou data HTTP. Sem prazo válido, ou em timeout de conexão, há recuo exponencial com variação aleatória. Timeout de leitura, HTTP 5xx ou resposta inconclusiva não autorizam repetição automática.
- O consumidor continua os outros canais. Se restarem só adiamentos, salva a próxima data, libera a vaga e devolve a campanha à fila. O agendador examina a fila a cada 20 segundos. O contador zerado indica que a espera mínima terminou. A disponibilidade da vaga e do provedor ainda pode adiar a tentativa.
- A sala Socket.IO exige acesso administrativo. O painel recupera o progresso por HTTP após recarga, reconexão ou quando o processo do socket difere do processo de envio.
- A limpeza diária elimina o texto, os pares autorizados e as tentativas individuais das novas campanhas encerradas há mais de 90 dias. Conserva os totais e a referência administrativa. A partir dessa limpeza não há reenvio ou continuação.

## Contrato HTTP

Caminhos relativos a `/api/system/bulk-notify`, com sessão administrativa e CSRF do painel.

1. `GET /contacts` lista canais, motivos de indisponibilidade, variáveis e usuários elegíveis. Use `?refresh=1` para atualizar também o diretório de mídia. O campo `push` separa configuração, funcionamento, disponibilidade, usuários e dispositivos. `placeholders` contém metadados traduzidos. Para testes, `GET /test/channels` lista motivos, destinos mascarados e dispositivos administrativos sem consultar o diretório.
2. `POST /preview` recebe `message` de até 8.000 caracteres, `target_audience` entre `active`, `blocked`, `all` e `specific` e, opcionalmente, `channels` entre `whatsapp`, `telegram`, `discord`, `webhook` e `push`. Para `specific`, envie `user_ids` com até 20.000 IDs. Para reenviar, passe `parent_id`. Para continuar, acrescente `resume: true`. Para teste, envie `message`, `test: true` e `channels` explícitos. Inclua `phone` apenas para WhatsApp e `device_id` inteiro apenas para Push. Público, IDs de destinatários, campanhas de origem e URLs arbitrárias são recusados.
3. Após confirmação, faça POST no caminho base com os mesmos dados, `confirmation` da prévia e `idempotency_key` ou o cabeçalho `Idempotency-Key`. Para campanhas reais com `review` ativo, confirme explicitamente com `acknowledge: true`. Para teste, use `POST /test`, `confirm: true` e a chave no JSON. Discord e Webhook também exigem `confirm_shared: true`. Use uma chave aleatória distinta por intenção. Se a resposta se perder, repita a mesma chave e o mesmo corpo. HTTP 202 indica registro na fila, 200 indica repetição e 409 sinaliza mudança de contexto ou conflito de chave.
4. `GET /<task_id>` consulta a situação. O GET na base aceita `page`, `q`, `from` e `to` em AAAA-MM-DD, `channel` e `status` em páginas de dez. `GET /<task_id>/deliveries` aceita `page`, `q`, `channel` e `status` para os registros individuais. As páginas começam em 1. A resposta individual inclui `total`, `page`, `pages` e `counts`. Os contadores preservam o filtro de usuário e canal ao alternar a situação.
5. `POST /<task_id>/cancel` exige `{"confirm": true}`.

## Atualização e reversão

Esta atualização mantém a revisão Alembic `f62c97b1ae03`. Ela não exige migração adicional. Campanhas anteriores continuam consultáveis. Para evitar duplicações, não tente continuar ou reenviar pares sem assinatura verificável. Tarefas pendentes com confirmação antiga exigem nova revisão.

1. Conclua ou cancele as campanhas e aguarde a confirmação antes de parar as instâncias. Faça backup consistente do banco e da configuração. Não misture consumidores de versões diferentes. Prévias e tarefas assinadas com as regras anteriores precisam de nova validação.
2. Atualize o código ou a imagem e os assets. Em instalação manual, execute `python -m pip install -r requirements.txt`, `python -m pip check`, `npm ci` e `npm run build`. O arranque por `run.py` executa `flask db upgrade`. Em instalação manual, aplique antes de iniciar os processos. A revisão `c731ba2de045` cria o histórico. A revisão incremental `f62c97b1ae03` acrescenta `bulk_targets`, `bulk_providers`, vaga única e próxima execução em `bulk_campaigns` e horário, contagem e motivo em `bulk_deliveries`. Não reconstrói `tasks`.
3. Confira o histórico, a nova finalidade do webhook e a prévia. Um webhook sem confirmação de finalidade individual passa a tratar dados como compartilhados.
4. Para voltar, esvazie a fila, pare os processos e preserve uma cópia atual. Para retornar a `585873a`, reinstale a versão, as dependências e os assets anteriores, sem downgrade de banco. Mantenha o envio em massa desativado operacionalmente até revisar as integrações e as assinaturas. Para versões anteriores, com o código novo, `flask db downgrade c731ba2de045` retorna à primeira rodada e **remove planos, limites persistidos e os novos metadados**. Para a versão anterior ao PR, `flask db downgrade b782a71cf104` remove também as tabelas de histórico detalhado. Reinstale a versão correspondente e os assets. Avalie alterações posteriores ao backup antes de qualquer restauração. Nunca restaure uma fila sem conferir os envios já realizados.

## Capturas com dados simulados

| Desktop de 1.440 px | Celular |
| --- | --- |
| ![Composição no tema claro](bulk-card-1440.png) | ![Composição escura em 390 px](bulk-card-390.png) |
| ![Conclusão sem cancelamento](concluida-1440.png) | ![Teste com resultado parcial](parcial-390.png) |
| ![Prévia com seleção reduzida](privacidade-1440.png) | ![Revisão do resumo em 360 px](privacidade-360.png) |
| ![Histórico claro](bulk-history-1440.png) | ![Histórico escuro em 390 px](bulk-history-390.png) |

Histórico com dez avisos e o dashboard já rolado em [1366 × 614](historico-longo-1366.png), [390 × 720](historico-longo-390.png) e [768 × 360](historico-longo-768.png).

[Canais expandidos](canais-360.png) · [Placeholders](placeholders-360.png) · [Teste administrativo](teste-360.png)

[Card em 360 px](bulk-card-360.png) · [768 px](bulk-card-768.png) · [1.024 px](bulk-card-1024.png) · [1.920 px](bulk-card-1920.png)

O teste de segurança usa um nome fictício com a sequência literal `<img>` para verificar que o navegador não a interpreta como marcação.

[Prévia em 390 px](privacidade-390.png) · [768 px](privacidade-768.png) · [1.024 px](privacidade-1024.png)

[Diário em 360 px](diario-360.png) · [390 px](diario-390.png) · [768 px](diario-768.png) · [1.024 px](diario-1024.png) · [1.440 px](diario-1440.png) · [Prévia do Telegram](previa-360.png)
