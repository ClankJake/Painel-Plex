# Telegram no Painel-Plex

## Conectar o bot

1. Em **Configurações → Notificações → Telegram**, ative o canal e salve o token do BotFather. Use um bot exclusivo para o painel.
2. Configure a URL pública HTTPS da aplicação. Na subaba **Autoatendimento**, mesmo com o menu privado desligado, escolha **Salvar alterações e conectar bot**. O painel registra as atualizações `message` e `callback_query` no webhook em `/api/telegram/webhook` com o segredo da aplicação. Preserve o cabeçalho `X-Telegram-Bot-Api-Secret-Token` no proxy e use a mesma chave da aplicação em todos os processos.
3. Se o bot já atende a outro serviço por webhook, configure outro token. O painel recusa a troca de um webhook externo. A API de convites continua disponível para os bots externos.

Com o canal habilitado e o autoatendimento desligado, o painel ainda aceita a confirmação para notificações. Os comandos privados de conta e renovação ficam desativados. Para oferecer o menu, informe o contato de suporte. Escolha as bibliotecas se aceitar solicitações de teste. Ao ligar o atendimento, apenas vínculos confirmados e coerentes com o perfil dão acesso ao menu.

## Confirmar pelo celular ou computador

Depois de resgatar o convite, escolha **Vincular Telegram**. No celular, abra o bot. No computador, escaneie o QR Code ou escolha **Abrir Telegram**. Toque em **Começar** na conversa privada. O QR Code é gerado pelo painel, contém o mesmo link e deve ficar em segredo.

Se o convite for destinado a um chat, confira a identificação parcial da conta e toque em **Confirmar vínculo** somente se reconhecer o resgate. **Recusar solicitação** encerra apenas esse pedido. O acesso à conta, a assinatura e os contatos existentes permanecem iguais. O chat de origem de um teste precisa coincidir com o chat que confirma. Um código de convite encaminhado, por si só, não permite consultar a assinatura. A página atualiza o resultado automaticamente. Se necessário, use **Verificar agora**.

O link vale **15 minutos**. **Gerar novo link** substitui a solicitação anterior. **Cancelar** invalida o link e o QR Code. Durante duas horas, o navegador que resgatou o convite pode iniciar outra solicitação e preencher os outros contatos. Depois desse prazo, use **Minha conta → Detalhes para Notificações**. Para trocar de chat, desvincule o anterior primeiro.

Se outra aba ou dispositivo gerar um pedido, o antigo perde o controle da vinculação. Escolha **Atualizar estado** para retomar explicitamente o pedido atual. Uma página antiga também precisa de nova confirmação antes de remover um contato alterado.

### Se a confirmação demorar

- Se perder a conexão, mantenha a página aberta. O painel preserva o QR Code e faz até três novas consultas, com intervalos de 2, 4 e 8 segundos ou o prazo maior indicado por `Retry-After`. Em seguida, use **Verificar agora**.
- Com webhook, voltar à página ou reabri-la recupera o estado e o prazo do servidor. O código original fica apenas na memória da página. Se precisar abrir o bot novamente e o link já não estiver disponível, gere outro.
- Sem webhook, recarregar a página perde o código necessário para consultar a fila. Escolha **Gerar novo link** e toque em **Começar** outra vez. No celular sem o aplicativo, o link HTTPS também pode ser aberto no navegador.
- Se a aprovação não chegar, use **Reenviar confirmação**. O botão fica disponível após um minuto. Cada reenvio invalida os botões anteriores e mantém o prazo original. Uma entrega incerta da mensagem final não desfaz a confirmação. Confira o estado no painel.

## Conferir um vínculo

Em **Usuários**, veja a situação no cartão e abra **Perfil** para consultar a data da confirmação, quando disponível.

| Situação | Acesso |
|---|---|
| Não vinculado | Nenhum contato registrado |
| Apenas notificações | Contato antigo ou cadastrado manualmente, sem acesso à conta pelo bot |
| Pendente | Aguardando prova pelo chat privado |
| Confirmado | Chat confirmado e sincronizado com o perfil |

O administrador pode remover o contato ou enviar instruções a um contato existente. Só o titular autenticado gera o desafio em Minha conta. Trocar o contato revoga a prova anterior. O contato administrativo deve ser o ID numérico positivo de um chat privado. Nomes de usuário, grupos e IDs em uso são recusados. Se receber um conflito, recarregue o perfil antes de continuar. Só a confirmação pelo Telegram habilita o acesso pelo bot. A edição pessoal de nome, telefone ou Discord preserva o Telegram mesmo com o autoatendimento desligado.

## Diagnóstico

Em **Configurações → Notificações → Telegram → Autoatendimento**, escolha **Diagnóstico da conexão → Verificar conexão** depois de salvar. A consulta usa `getMe` e `getWebhookInfo` sob demanda e mostra a hora da verificação, o bot, o modo de recebimento, a fila e falhas de entrega. A contagem de IDs inválidos, duplicados e vínculos divergentes é local e funciona inclusive com o canal desligado. Confira os perfis envolvidos antes de corrigir registros antigos. O diagnóstico não altera dados.

Se o webhook do painel recebe apenas mensagens, escolha **Atualizar conexão** e confirme para registrar os dois tipos de evento. Até a atualização, vínculos simples ainda funcionam. Convites com destinatário exigem que os botões estejam habilitados. Esse passo também é necessário após trocar a chave da aplicação. Se a configuração apontar para um webhook externo, mantenha-o e use outro bot. O painel nunca remove o webhook automaticamente.

**Operacional** indica que o bot respondeu a `getMe`. **Habilitado** descreve configuração ou filtros. A entrega ao painel e o segredo registrado não podem ser verificados por `getWebhookInfo`. O diagnóstico não envia mensagens.

Segundo a [Telegram Bot API](https://core.telegram.org/bots/api#webhookinfo), a ausência de filtro e a lista vazia em `WebhookInfo` são compatíveis com mensagens e callbacks. Omitir `allowed_updates` no próprio [getUpdates](https://core.telegram.org/bots/api#getupdates) mantém o filtro anterior do token. O painel respeita esse filtro. Um filtro explícito incompatível, uma fila cheia ou um webhook externo impedem a criação de pedidos que não possam ser atendidos. Uma fila sem webhook não comprova uso exclusivo do token. Para garantir o encaminhamento, use um bot exclusivo e conecte o webhook.

Os textos em **Mensagens do bot** continuam aceitando as variáveis anteriores. A aprovação aceita `{usuario}` mascarado e `{validade}`. A mensagem de sucesso aceita `{usuario}`, `{telas}`, `{vencimento}`, `{tempo_restante}`, `{indicador}` e `{situacao}`. A janela de aviso segue **Dias para notificar o vencimento** e o horário segue o fuso do painel.

- **Webhook do painel**. A página consulta o estado no banco. Se o bot não responder, confira a URL HTTPS, o token e a configuração do proxy. Reconecte o bot nas configurações se tiver trocado a chave da aplicação.
- **Sem webhook**. O painel procura o comando na fila por `getUpdates` sem avançar o offset. O Telegram retorna até 100 atualizações pendentes. Se a fila estiver cheia ou outro consumidor receber as mensagens primeiro, configure um bot dedicado com webhook. Não descarte as atualizações de outro serviço.
- **Falha de comunicação ou limite de requisições**. Aguarde e tente novamente. O resgate continua válido. Um envio de confirmação com resultado incerto não é repetido automaticamente. Confira o vínculo no painel e desbloqueie o bot se necessário.
- **Auditoria**. Consulte os eventos de solicitação, confirmação, recusa, expiração observada, cancelamento, conflito, remoção e falha. Não compartilhe tokens ou links de vínculo ao pedir suporte.

## Contrato para clientes do painel

- A API de criação de convites para bots externos mantém o contrato. Os controles seguintes são das páginas do painel e exigem a sessão correspondente.
- Em `POST /api/telegram/status` ou `POST /api/invites/claim/telegram/status`, envie `acao=retomar` ao carregar a página ou após o usuário solicitar a atualização. Para acompanhar, envie `acao=acompanhar` e a `versao` recebida. A verificação da fila usa `acao=verificar`, `versao` e o `codigo` original. A consulta legada explícita `acao=status` sem referência retorna 409. A consulta sem ação informa a situação sem entregar o controle do desafio.
- Em `POST /api/telegram/vincular` ou `POST /api/invites/claim/telegram`, envie `acao=gerar` para iniciar. Para substituir uma solicitação acompanhada, cancelar ou reenviar, envie também sua `versao`. As ações `cancelar` e `reenviar` sem versão retornam 409.
- Para remover em `POST /api/telegram/desvincular`, envie `telegram_revisao` da consulta autenticada e, se houver solicitação, `telegram_versao` com a versão do desafio. Para alterações do contato em `/api/users/profile/<id>` e remoção em `/api/telegram/admin/<id>`, use os dois campos devolvidos pelo GET do perfil. A revisão opaca identifica o contato e a confirmação. Não a derive do ID ou da versão temporária.
- Em conflito de revisão (409), confira o estado atualizado ou reabra o perfil e peça nova confirmação. Nunca repita a remoção automaticamente. Recarregue páginas antigas após atualizar o painel.

## Atualização

Faça backup antes da atualização. Recrie a imagem Docker para instalar `qrcode` e execute as migrações usuais. A revisão `ef54c3aa31bf` adiciona metadados opcionais a `invitations` e `telegram_vinculos`. Preserva os contatos e vínculos existentes. Confirmações antigas podem não ter data. A revisão seguinte, `b782a71cf104`, guarda o hash da aprovação, o horário do último envio e a indicação de falha. Não impõe unicidade sobre contatos históricos. Atualize todos os workers juntos. Comandos de aprovação emitidos pela versão anterior continuam válidos até o prazo original ou até o reenvio. O downgrade para `ef54c3aa31bf` descarta os dados de reenvio e exige gerar um novo link para usar os botões recentes.
