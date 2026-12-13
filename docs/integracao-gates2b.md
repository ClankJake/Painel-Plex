# Integração com a Gates2b (PIX)

Guia para configurar o gateway de pagamentos **Gates2b** no Painel Plex.

> **Migração da BPIX:** a Gates2b é a continuação do antigo gateway BPIX
> (`api.bpix.app` → `api.gates2b.com`). Se já tinha a BPIX configurada, as suas
> credenciais são migradas **automaticamente** no primeiro arranque após a
> atualização. O endereço `/api/payments/webhook/bpix` continua disponível,
> mas notificações sem assinatura não autorizam a renovação.

---

## 1. Obter a chave de API

1. Aceda a **https://painel.gates2b.com**
2. Vá a **Integração** (Integration)
3. Copie a sua **API Key**

A chave é usada no cabeçalho `Authorization: Bearer {chave}` de todos os pedidos.

> ⚠️ Trate a chave como uma senha. Quem a tiver pode criar cobranças na
> sua conta. No Painel Plex ela é guardada mascarada e nunca é devolvida em claro
> pela API de configurações.

---

## 2. Configurar o retorno das cobranças

Configure o URL Base público da aplicação com HTTPS. O painel envia à Gates2b
um `webhookUrl` próprio para cada cobrança com o parâmetro `assinatura`.
O proxy deve preservar a query string. Evite registrar ou divulgar esse URL,
pois a assinatura é específica da cobrança.

A conciliação periódica também consulta o gateway quando a notificação se
perde. Uma URL fixa configurada na conta não contém a assinatura individual.

---

## 3. Configurar no Painel Plex

Vá a **Configurações → Pagamentos → Gates2b**:

| Campo | Descrição |
|---|---|
| **Ativar Gates2b** | Liga o gateway. Enquanto estiver desligado, nada é inicializado. |
| **Token de Autorização** | A API Key copiada no passo 1. |
| **Valor mínimo aceite (R$)** | Padrão `3.00`. Ver secção abaixo. |

Clique em **Testar Conexão** antes de gravar. O teste usa o endpoint dedicado
`/api-key/validate`, que confirma se a chave é válida e mostra a data de
expiração, se existir.

---

## 4. Valor mínimo

A Gates2b **recusa cobranças abaixo do valor mínimo** configurado na sua conta,
devolvendo HTTP 400. O mínimo por omissão é **R$ 3,00** — nenhuma conta tem taxa
inferior a esse valor.

O painel valida esse limite **antes** de contactar o gateway, para que o
usuário receba uma mensagem clara em vez de um erro cru da API.

Isto é relevante em três situações:

- **Planos muito baratos** — se um plano custar menos que o mínimo, a cobrança
  falha sempre. Ajuste o preço ou use outro gateway para esse plano.
- **Cupões de desconto elevado** — um cupão que baixe o valor abaixo do mínimo
  impede a cobrança. Cupões de 100% são tratados à parte (renovação gratuita,
  sem contactar o gateway).
- **Upgrade proporcional (pro-rata)** — a diferença a pagar pode ser pequena.
  Configure o *Valor mínimo cobrável* do pro-rata (Configurações → Pagamentos)
  igual ou superior ao mínimo da Gates2b, para que valores muito baixos sejam
  concedidos gratuitamente em vez de gerarem uma cobrança recusada.

---

## 5. Como funciona o fluxo

```
Usuário escolhe o plano
        ↓
Painel cria a cobrança:  POST https://api.gates2b.com/charge
   (paymentMethod: "PIX", com chave de idempotência e webhookUrl)
        ↓
Gates2b devolve QR Code (imagem base64) + código copia-e-cola
        ↓
Usuário paga
        ↓
Gates2b chama o webhook: POST /api/payments/webhook/gates2b
        ↓
Painel confirma o pagamento e renova a subscrição
```

### Dados enviados na cobrança

```json
{
  "grossAmount": "30.00",
  "currency": "BRL",
  "paymentMethod": "PIX",
  "externalReference": "uuid-gerado-pelo-painel",
  "description": "Pagamento para usuário - Renovacao Plex - 3 Telas",
  "expiresAt": "2026-08-24T12:20:00.000Z",
  "attemptIdempotencyKey": "uuid-gerado-pelo-painel",
  "webhookUrl": "https://SEU-DOMINIO/api/payments/webhook/gates2b",
  "customerMeta": { "name": "Nome do Usuário", "email": "usuário@exemplo.com" }
}
```

> **Nota:** `grossAmount` é enviado como **string** (`"30.00"`), não como número —
> é o que a API exige.

**Idempotência:** o `attemptIdempotencyKey` é derivado da referência do pedido. Se
um pedido for repetido (por exemplo após um timeout de rede, em que a cobrança
pode já ter sido criada), a Gates2b devolve a cobrança existente em vez de criar
uma segunda — evitando cobranças duplicadas ao mesmo cliente.

**Webhook por cobrança:** o painel envia o `webhookUrl` em cada pedido, além do
que estiver configurado no painel do gateway. Isto torna a integração mais
robusta caso o URL não esteja (ou esteja mal) registado.

O painel guarda o `id` da cobrança (`chg_...`) como identificador interno.

### ⚠️ Migração do endpoint /payments

O endpoint antigo `/payments` foi **descontinuado a 01/09/2026**. O painel usa
agora o `/charge`. Não é preciso fazer nada: a alteração é interna.

A consulta usa `GET /charge/me/{id}` para Gates2b. Para BPIX, o painel tenta
`GET /payments/{id}` com o identificador histórico e verifica também o
`transaction_pix_id`. O provedor pode já não disponibilizar esses registros.
Sem confirmação verificável, confira o extrato e siga as orientações de
[conciliação e recuperação](recuperacao-de-pagamentos.md).

### Confirmação

O painel reconhece estados de pagamento concluído como `PAID` e
`PAYMENT_RECEIVED`. Exige o valor bruto recebido (`grossAmount` ou `amount`)
igual ao da cobrança. Divergências de moeda, método ou referência e valores
reembolsados impedem a confirmação automática.

---

## 6. Resolução de problemas

**"O serviço de pagamento Gates2b não está configurado corretamente"**
O token está vazio ou o gateway está desativado. Verifique Configurações →
Pagamentos → Gates2b.

**Estado "OFFLINE" no painel de diagnóstico**
O gateway está ativado mas sem token válido. Use o botão *Testar Conexão* para
confirmar a chave.

**"Falha na autenticação: o Token parece ser inválido" (HTTP 401)**
A chave expirou ou foi revogada. Gere uma nova em painel.gates2b.com → Integração.

**Pagamento feito mas a subscrição não renovou**
Verifique se o domínio é acessível, se a assinatura chega intacta e se
o gateway ainda responde à consulta. Confira o estado da cobrança e as
pendências antes de qualquer ajuste manual.

**"O valor mínimo aceite pelo gateway é de R$ 3,00"**
O valor da cobrança ficou abaixo do mínimo. Ver secção 4.

---

## 7. Nota sobre outros métodos de pagamento

A Gates2b também suporta **cartão de crédito** (`POST /payments/v1/card`) e
**criptomoedas** (`POST /payments/v2/crypto`, noutro domínio). Estes métodos
**não estão integrados** no painel — a integração cobre apenas PIX, tal como
acontecia com a BPIX.
