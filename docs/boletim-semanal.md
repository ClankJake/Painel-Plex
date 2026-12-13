# Boletim semanal

O painel gera um JPEG com os pôsteres e as sinopses curtas dos últimos sete dias. O envio começa **desativado**. A tarefa roda às sextas-feiras, por padrão às **18h** no fuso do painel (variável `TZ`).

## Como configurar

1. Em **Configurações → Notificações**, ative os canais que deseja usar e salve as credenciais.
2. Em **Configurações → Tarefas Agendadas → Boletim semanal**, use **Ver prévia sem enviar**. A prévia é exclusiva do administrador e usa o servidor já configurado. Confira o público antes de publicar, pois a seleção considera todas as bibliotecas visíveis para o servidor do painel.
3. Preencha os grupos ou canais desejados. Separe vários IDs por vírgulas. Para Discord e webhook, marque as opções correspondentes.
4. Ajuste o horário, marque **Ativar envio semanal** e salve. Para interromper os envios, desmarque a opção e salve novamente.

| Canal | Destino e requisitos |
| --- | --- |
| Telegram | ID negativo de grupo ou canal, como `-100123456789`, ou nome público como `@meucanal`. O bot precisa de permissão para publicar fotos. |
| WhatsApp | ID completo do grupo, como `120363123456789@g.us`, ou do canal, como `123456@newsletter`. A conta vinculada deve poder publicar ali. O suporte a imagens e canais depende da versão e do plano do Evolution, GOWA ou WAHA. O provedor personalizado pode receber o formato de webhook abaixo. |
| Discord | Usa o webhook do canal configurado em Notificações. Envia o JPEG como anexo e desativa menções na legenda. |
| Webhook | Usa a URL e o cabeçalho de autorização configurados em Notificações. O receptor deve aceitar um POST JSON com a imagem em Base64. |

O boletim não usa o chat administrativo do Telegram nem os contatos individuais cadastrados no painel. Uma falha de envio é registrada por canal e os demais destinos continuam recebendo a edição.

## Como o painel escolhe os títulos

- **Novidades da Semana** mostra até três obras distintas entre as 250 adições mais recentes. Episódios novos contam como novidade da série.
- **Os mais assistidos pelos assinantes** mostra até três títulos por número de reproduções registradas. Episódios da mesma série são somados. Em caso de empate, a reprodução mais recente vem primeiro. Entram os perfis ativos do servidor, exceto o administrador, contas bloqueadas, contas em teste e perfis ocultos do ranking. O card não identifica ninguém.
- O histórico segue a fonte de estatísticas do painel. No Plex, o Tautulli tem preferência quando configurado. Sem ele, o Plex registra itens marcados como vistos. No Jellyfin, o plugin Playback Reporting registra repetições. Sem ele, o servidor informa apenas a última reprodução por usuário e item. Valem os limites de histórico da fonte.
- Se faltar um pôster ou uma sinopse, o card usa uma indicação visual ou textual. Se só uma seção tiver títulos, ela ocupa a edição. Se ambas estiverem vazias, não há envio.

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
