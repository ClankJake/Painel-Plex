# Telegram no Painel-Plex

## Conectar o bot

1. Em **Configurações → Notificações → Telegram**, ative o canal e salve o token do BotFather. Use um bot exclusivo para o painel.
2. Para oferecer o menu, configure a URL pública HTTPS da aplicação e o contato de suporte. Ative o autoatendimento e escolha **Salvar alterações e conectar bot**. O painel registra as atualizações `message` e `callback_query` no webhook em `/api/telegram/webhook` com o segredo da aplicação. Preserve o cabeçalho `X-Telegram-Bot-Api-Secret-Token` no proxy e use a mesma chave da aplicação em todos os processos.
3. Se o bot já atende a outro serviço por webhook, configure outro token. O painel recusa a troca de um webhook externo. A API de convites continua disponível para os bots externos.

Com o canal habilitado e o autoatendimento desligado, o painel ainda aceita a confirmação para notificações. Os comandos privados de conta e renovação ficam desativados. Ao ligar o atendimento, apenas vínculos confirmados e coerentes com o perfil dão acesso ao menu.

## Confirmar pelo celular ou computador

Depois de resgatar o convite, escolha **Vincular Telegram**. No celular, abra o bot. No computador, escaneie o QR Code ou escolha **Abrir Telegram**. Toque em **Começar** na conversa privada. O QR Code é gerado pelo painel, contém o mesmo link e deve ficar em segredo.

Se o convite for destinado a um chat, confira a identificação parcial da conta e toque em **Confirmar vínculo** somente se reconhecer o resgate. **Recusar solicitação** encerra apenas esse pedido. O acesso à conta, a assinatura e os contatos existentes permanecem iguais. O chat de origem de um teste precisa coincidir com o chat que confirma. Um código de convite encaminhado, por si só, não permite consultar a assinatura. A página atualiza o resultado automaticamente. Se necessário, use **Verificar agora**.

O link vale **15 minutos**. **Gerar novo link** substitui a solicitação anterior. **Cancelar** invalida o link e o QR Code. Durante duas horas, o navegador que resgatou o convite pode iniciar outra solicitação e preencher os outros contatos. Depois desse prazo, use **Minha conta → Detalhes para Notificações**. Para trocar de chat, desvincule o anterior primeiro.

### Se a confirmação demorar

- Se perder a conexão, mantenha a página aberta. O painel preserva o QR Code e faz até três novas consultas, com intervalos de 2, 4 e 8 segundos ou o prazo maior indicado por `Retry-After`. Em seguida, use **Verificar agora**.
- Com webhook, voltar à página ou reabri-la recupera o estado e o prazo do servidor. O código original fica apenas na memória da página. Se precisar abrir o bot novamente e o link já não estiver disponível, gere outro.
- Sem webhook, recarregar a página perde o código necessário para consultar a fila. Escolha **Gerar novo link** e toque em **Começar** outra vez. No celular sem o aplicativo, o link HTTPS também pode ser aberto no navegador.
- Se a aprovação não chegar, use **Não recebeu a mensagem? Reenviar confirmação**. O botão fica disponível após um minuto. Cada reenvio invalida os botões anteriores e mantém o prazo original. Uma entrega incerta da mensagem final não desfaz a confirmação. Confira o estado no painel.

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

Em **Configurações → Notificações → Telegram → Autoatendimento**, escolha **Verificar conexão** depois de salvar. A consulta usa `getMe` e `getWebhookInfo` sob demanda e mostra a hora da verificação, o bot, o modo de recebimento, a fila e falhas de entrega. A contagem de IDs inválidos, duplicados e vínculos divergentes é local e funciona inclusive com o canal desligado. Confira os perfis envolvidos antes de corrigir registros antigos. O diagnóstico não altera dados.

Se o webhook do painel recebe apenas mensagens, escolha **Salvar alterações e conectar bot** para atualizar os tipos de eventos. Esse passo também é necessário após trocar a chave da aplicação. Se a configuração apontar para um webhook externo, mantenha-o e use outro bot. O painel nunca remove o webhook automaticamente.

Os textos em **Mensagens do bot** continuam aceitando as variáveis anteriores. A aprovação aceita `{usuario}` mascarado e `{validade}`. A mensagem de sucesso aceita `{usuario}`, `{telas}`, `{vencimento}`, `{tempo_restante}`, `{indicador}` e `{situacao}`. A janela de aviso segue **Dias para notificar o vencimento** e o horário segue o fuso do painel.

- **Webhook do painel**. A página consulta o estado no banco. Se o bot não responder, confira a URL HTTPS, o token e a configuração do proxy. Reconecte o bot nas configurações se tiver trocado a chave da aplicação.
- **Sem webhook**. O painel procura o comando na fila por `getUpdates` sem avançar o offset. O Telegram retorna até 100 atualizações pendentes. Se a fila estiver cheia ou outro consumidor receber as mensagens primeiro, configure um bot dedicado com webhook. Não descarte as atualizações de outro serviço.
- **Falha de comunicação ou limite de requisições**. Aguarde e tente novamente. O resgate continua válido. Um envio de confirmação com resultado incerto não é repetido automaticamente. Confira o vínculo no painel e desbloqueie o bot se necessário.
- **Auditoria**. Consulte os eventos de solicitação, confirmação, recusa, expiração observada, cancelamento, conflito, remoção e falha. Não compartilhe tokens ou links de vínculo ao pedir suporte.

## Atualização

Faça backup antes da atualização. Recrie a imagem Docker para instalar `qrcode` e execute as migrações usuais. A revisão `ef54c3aa31bf` adiciona metadados opcionais a `invitations` e `telegram_vinculos`. Preserva os contatos e vínculos existentes. Confirmações antigas podem não ter data. A revisão seguinte, `b782a71cf104`, guarda o hash da aprovação, o horário do último envio e a indicação de falha. Não impõe unicidade sobre contatos históricos. Atualize todos os workers juntos. Comandos de aprovação emitidos pela versão anterior continuam válidos até o prazo original ou até o reenvio. O downgrade para `ef54c3aa31bf` descarta os dados de reenvio e exige gerar um novo link para usar os botões recentes.
