# Boletim semanal

O painel gera um JPEG com os pôsteres e as sinopses curtas dos últimos sete dias. O envio começa **desativado**. A tarefa roda às sextas-feiras, por padrão às **18h** no fuso do painel (variável `TZ`).

## Como configurar

1. Em **Configurações → Notificações**, ative os canais que deseja usar e salve as credenciais.
2. Em **Configurações → Tarefas Agendadas → Boletim semanal**, use **Ver prévia sem enviar**. A prévia é exclusiva do administrador e usa o servidor já configurado. Confira o público antes de publicar, pois a seleção considera todas as bibliotecas visíveis para o servidor do painel.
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

O envio privado é opcional e vem desligado. Ele usa os telefones válidos dos perfis ativos do servidor, exceto o administrador, contas bloqueadas e contas em teste. O painel normaliza os números, envia uma vez por telefone e respeita o intervalo de envio em massa. A privacidade do ranking continua independente dessa opção.

O boletim não usa o chat administrativo do Telegram. Uma falha de envio é registrada por canal e os demais destinos continuam recebendo a edição.

## Como conferir os envios

Em **Configurações → Logs**, procure por **Boletim semanal**. Mantenha o nível **INFO** para acompanhar também as execuções bem-sucedidas. Cada agendamento, teste ou prévia recebe um código curto. Procure pelo mesmo código para reunir as etapas de uma execução.

- O painel registra o período consultado, a quantidade de títulos em cada seção e os destaques sem pôster ou sinopse. Se faltar conteúdo, o log diferencia uma semana sem títulos de uma falha na consulta.
- Cada canal mostra quantos envios o provedor aceitou. Quando há vários destinos no Telegram ou WhatsApp, a posição da falha segue a ordem dos IDs salvos, sem duplicatas. O WhatsApp privado agrupa as falhas por motivo. Os registros do boletim omitem telefones, IDs, URLs, credenciais e o texto das respostas dos serviços.
- O resumo final informa a duração, os envios aceitos, as falhas ou envios sem confirmação e os lotes ignorados. Cada canal forma um lote. No WhatsApp, os grupos e canais formam um lote e os números privados formam outro.
- Em caso de **HTTP 401**, confira as credenciais. Para **HTTP 403**, confira as permissões de publicação. **HTTP 429** indica que o serviço limitou as requisições. Se o tempo de resposta se esgotar, confira o destino antes de repetir o envio para evitar duplicatas.

O aceite do provedor indica que ele recebeu a solicitação. A entrega ao aparelho e a leitura da mensagem dependem do canal.

## Como o painel escolhe os títulos

- **Novidades da Semana** lista até 10 obras distintas entre as 250 adições mais recentes. Episódios novos contam como novidade da série.
- **Os mais assistidos pelos assinantes** lista até 10 títulos por número de reproduções registradas. Episódios da mesma série são somados. Em caso de empate, a reprodução mais recente vem primeiro. Entram os perfis ativos do servidor, exceto o administrador, contas bloqueadas, contas em teste e perfis ocultos do ranking. O card não identifica ninguém.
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
