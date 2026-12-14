# Boletim semanal

O painel gera um JPEG com os pôsteres e as sinopses curtas dos últimos sete dias. O envio começa **desativado**. A tarefa roda às sextas-feiras, por padrão às **18h** no fuso do painel (variável `TZ`).

**Ao atualizar uma instalação existente**, aplique as migrações do painel e selecione as bibliotecas. A revisão `82bc175fde24` cria a tabela de controle de entregas. Um agendamento antigo sem bibliotecas autorizadas não publica conteúdo até o administrador salvar a seleção.

## Como configurar

1. Em **Configurações → Notificações**, ative os canais que deseja usar e salve as credenciais.
2. Em **Configurações → Tarefas Agendadas → Boletim semanal**, marque apenas as **Bibliotecas autorizadas** para todo o público da edição. Defina o mínimo de espectadores distintos, salve e clique em **Ver prévia sem enviar**. A prévia e o teste usam a seleção salva. Confira a seleção novamente se trocar de servidor, alterar a fonte ou renomear bibliotecas.
3. Em **Destinos do WhatsApp**, marque os grupos pelo nome. A lista é carregada da conta conectada. Use **Atualizar grupos** para consultar novamente. Para adicionar canais ou grupos ausentes da lista, abra **Editar IDs ou incluir um canal manualmente**. Uma falha na consulta preserva os IDs selecionados.
4. Para enviar só aos grupos e canais do WhatsApp, mantenha o envio privado desmarcado. Se quiser enviar apenas no privado, desmarque os grupos, retire os IDs manuais e marque **Enviar no privado de cada assinante ativo com WhatsApp cadastrado**. Ao combinar as opções, quem participa de um grupo também pode receber uma cópia no privado.
5. Para conferir a entrega, informe seu número com DDD em **Seu WhatsApp para teste** e clique em **Enviar boletim de teste**. A mensagem vai apenas para o número informado, inclusive com o agendamento desligado. O painel não salva o número de teste.
6. Escolha os demais canais desejados. Separe os IDs do Telegram por vírgulas. Para Discord e webhook, marque as opções correspondentes.
7. Ajuste o horário, marque **Ativar envio semanal** e salve. Para interromper os envios, desmarque a opção e salve novamente.

| Canal | Destino e requisitos |
| --- | --- |
| Telegram | ID negativo de grupo ou canal, como `-100123456789`, ou nome público como `@meucanal`. O bot precisa de permissão para publicar fotos. |
| WhatsApp | ID completo do grupo, como `120363123456789@g.us`, ou do canal, como `123456@newsletter`. A conta vinculada deve poder publicar ali. O suporte a imagens e canais depende da versão e do plano do Evolution, GOWA ou WAHA. O provedor personalizado pode receber o formato de webhook abaixo. |
| Discord | Usa o webhook do canal configurado em Notificações. Envia o JPEG como anexo e desativa menções na legenda. |
| Webhook | Usa a URL e o cabeçalho de autorização configurados em Notificações. O receptor deve aceitar um POST JSON com a imagem em Base64. |

O envio privado é opcional e vem desligado. Ele usa os telefones válidos de assinantes ativos com acesso vigente, inclusive vitalícios. Ficam de fora administradores, bloqueados, testes sem conversão e contas vencidas, mesmo antes do bloqueio automático. Um vencimento de assinatura válido substitui o teste anterior. O painel normaliza os números, envia uma vez por telefone e respeita o intervalo de envio em massa. A privacidade do ranking continua independente dessa opção.

O boletim não usa o chat administrativo do Telegram. Uma falha de envio é registrada por canal e os demais destinos continuam recebendo a edição.

## Como conferir os envios

Em **Configurações → Logs**, procure por **Boletim semanal**. Mantenha o nível **INFO** para acompanhar também as execuções bem-sucedidas. Cada agendamento, teste ou prévia recebe um código curto. Procure pelo mesmo código para reunir as etapas de uma execução.

- O painel registra o período consultado, a quantidade de títulos em cada seção e os destaques sem pôster ou sinopse. Se faltar conteúdo, o log diferencia uma semana sem títulos de uma falha na consulta.
- Cada canal mostra quantos envios o provedor aceitou. Quando há vários destinos no Telegram ou WhatsApp, a posição da falha segue a ordem dos IDs salvos, sem duplicatas. O WhatsApp privado agrupa as falhas por motivo. Os registros do boletim omitem telefones, IDs, URLs, credenciais e o texto das respostas dos serviços.
- O resumo final informa a duração, os envios aceitos, as falhas ou envios sem confirmação e os lotes ignorados. Cada canal forma um lote. No WhatsApp, os grupos e canais formam um lote e os números privados formam outro.
- Em caso de **HTTP 401**, confira as credenciais. Para **HTTP 403**, confira as permissões de publicação. **HTTP 429** indica que o serviço limitou as requisições. Se o tempo de resposta se esgotar, confira o destino antes de repetir o envio para evitar duplicatas.

O painel reserva cada destino por canal e semana ISO no fuso do painel antes de contatar o provedor. A tabela guarda uma assinatura HMAC do destino, calculada com a chave secreta do painel. A prévia e o teste individual ficam fora desse controle.

- **Aceita** indica que o provedor aceitou a solicitação. A entrega ao aparelho e a leitura dependem do canal.
- **Falha definitiva** indica recusa explícita, inclusive quando a API de WhatsApp responde com HTTP 200 e informa erro no corpo.
- **Entrega incerta** inclui interrupção durante o envio, tempo esgotado ou resposta que não comprova o aceite. Confira o destino antes de qualquer intervenção manual.

Se o agendamento rodar novamente na mesma semana, só os destinos ainda sem registro serão tentados. Restaurar uma base anterior ao envio ou trocar a chave secreta pode impedir o reconhecimento dos registros anteriores.

## Como o painel escolhe os títulos

- **Novidades da Semana** lista até 10 títulos distintos. O painel consulta até oito páginas de 250 adições no Plex ou Tautulli e até oito por biblioteca autorizada no Jellyfin. Os episódios novos contam como uma novidade da série.
- **Os mais assistidos pelos assinantes** ordena até 10 títulos por número de espectadores distintos. Cada assinante conta uma vez por filme ou série, mesmo que assista a vários episódios. O padrão é **3 espectadores por título**, com mínimo configurável a partir de 2. Empates favorecem a reprodução mais recente. A contagem de exibições no mosaico inclui repetições. Valem os mesmos critérios de vigência do envio privado, sem exigir telefone e excluindo perfis ocultos do ranking.
- O histórico segue a fonte de estatísticas do painel. No Plex, o Tautulli tem preferência quando configurado. Sem ele, o Plex registra itens marcados como vistos. No Jellyfin, o plugin Playback Reporting registra repetições. Sem ele, o servidor informa apenas a última reprodução por usuário e item. Valem os limites de histórico da fonte.
- Se faltar um pôster ou uma sinopse, o card usa uma indicação visual ou textual. Se só uma seção tiver títulos, ela ocupa a edição. Se ambas estiverem vazias, não há envio.

A legenda lista até 20 títulos ao todo. O mosaico exibe os três primeiros de cada seção, com pôsteres e sinopses. Se a legenda ficar longa, o painel abrevia os nomes maiores com reticências, preservando a ordem e as duas listas. O cálculo inclui o nome do painel, a data, as quebras de linha e, no teste, o prefixo `[TESTE]`.

O painel usa um teto de 1.024 caracteres para a legenda da foto no Telegram e no WhatsApp e de 2.000 para o texto do Discord e do webhook genérico. O teto do webhook é uma escolha do painel, pois cada receptor pode impor seu próprio limite. A contagem usa unidades UTF-16 para reservar espaço suficiente para emojis.

O Pillow monta o card em memória. A imagem Docker inclui a fonte DejaVu Sans. Em instalações manuais, instale `fonts-dejavu-core` para obter a mesma tipografia.

## Exemplo de corpo do webhook

```json
{
  "event": "weekly_digest",
  "content": "Cine Clube • 11/12/2026\n\nNovidades da Semana\n• Farol do Norte",
  "filename": "boletim.jpg",
  "mime_type": "image/jpeg",
  "image_base64": "/9j/..."
}
```

O exemplo abrevia o conteúdo de `image_base64`. Decodifique o campo diretamente, sem prefixo de URL de dados. Responda com HTTP 2xx para confirmar o recebimento.
