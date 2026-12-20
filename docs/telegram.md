# Telegram no Painel-Plex

## Conectar o bot

1. Em **Configurações → Notificações → Telegram**, ative o canal e salve o token do BotFather. Use um bot exclusivo para o painel.
2. Para oferecer o menu, configure a URL pública HTTPS da aplicação e o contato de suporte. Ative o autoatendimento e escolha **Salvar alterações e conectar bot**. O painel registra o webhook em `/api/telegram/webhook` com o segredo da aplicação. Preserve o cabeçalho `X-Telegram-Bot-Api-Secret-Token` no proxy e use a mesma chave da aplicação em todos os processos.
3. Se o bot já atende a outro serviço por webhook, configure outro token. O painel recusa a troca de um webhook externo. A API de convites continua disponível para os bots externos.

Com o canal habilitado e o autoatendimento desligado, o painel ainda aceita a confirmação para notificações. Os comandos privados de conta e renovação ficam desativados. Ao ligar o atendimento, apenas vínculos confirmados e coerentes com o perfil dão acesso ao menu.

## Confirmar pelo celular ou computador

Depois de resgatar o convite, escolha **Vincular Telegram**. No celular, abra o bot. No computador, escaneie o QR Code ou escolha **Abrir Telegram**. Toque em **Começar** na conversa privada. O QR Code é gerado pelo painel, contém o mesmo link e deve ficar em segredo.

Se o convite for destinado a um chat, confira a identificação parcial da conta e aprove apenas um resgate que você reconhece. O chat de origem de um teste precisa coincidir com o chat que confirma. Um código de convite encaminhado, por si só, não permite consultar a assinatura. A página atualiza o resultado automaticamente. Se necessário, use **Verificar agora**.

O link vale **15 minutos**. **Gerar novo link** substitui a solicitação anterior. **Cancelar** invalida o link e o QR Code. Durante duas horas, o navegador que resgatou o convite pode iniciar outra solicitação e preencher os outros contatos. Depois desse prazo, use **Minha conta → Detalhes para Notificações**. Para trocar de chat, desvincule o anterior primeiro.

## Conferir um vínculo

Em **Usuários**, veja a situação no cartão e abra **Perfil** para consultar a data da confirmação, quando disponível.

| Situação | Acesso |
|---|---|
| Não vinculado | Nenhum contato registrado |
| Apenas notificações | Contato antigo ou cadastrado manualmente, sem acesso à conta pelo bot |
| Pendente | Aguardando prova pelo chat privado |
| Confirmado | Chat confirmado e sincronizado com o perfil |

O administrador pode remover o contato ou enviar instruções a um contato existente. Só o titular autenticado gera o desafio em Minha conta. Trocar o contato revoga a prova anterior. A edição de outros campos não deve alterar o vínculo.

## Diagnóstico

- **Webhook do painel**. A página consulta o estado no banco. Se o bot não responder, confira a URL HTTPS, o token e a configuração do proxy. Reconecte o bot nas configurações se tiver trocado a chave da aplicação.
- **Sem webhook**. O painel procura o comando na fila por `getUpdates` sem avançar o offset. O Telegram retorna até 100 atualizações pendentes. Se a fila estiver cheia ou outro consumidor receber as mensagens primeiro, configure um bot dedicado com webhook. Não descarte as atualizações de outro serviço.
- **Falha de comunicação ou limite de requisições**. Aguarde e tente novamente. O resgate continua válido. Um envio de confirmação com resultado incerto não é repetido automaticamente. Confira o vínculo no painel e desbloqueie o bot se necessário.
- **Auditoria**. Consulte os eventos de solicitação, confirmação, expiração observada, cancelamento, conflito, remoção e falha. Não compartilhe tokens ou links de vínculo ao pedir suporte.

## Atualização

Faça backup antes da atualização. Recrie a imagem Docker para instalar `qrcode` e execute as migrações usuais. A revisão `ef54c3aa31bf` adiciona metadados opcionais a `invitations` e `telegram_vinculos`. Preserva os contatos e vínculos existentes. Confirmações antigas podem não ter data. Gere outro link para solicitações iniciadas antes da atualização. O downgrade remove os novos metadados, inclusive o histórico de data da confirmação.
