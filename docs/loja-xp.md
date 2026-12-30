# Loja de XP

A loja começa desativada. O assinante troca saldo por dias de assinatura, uma tela temporária ou um cupom pessoal. O resgate preserva os pontos de progressão, o nível e o ranking. A área **Meus resgates** continua disponível se a loja for desativada e o sistema de XP permanecer ligado.

## Ativação

1. Faça um backup do diretório de configuração, incluindo os bancos do painel e do agendador. Pare os processos da versão antiga. Na instalação a partir do código, execute `flask db upgrade` e `npm run build`, depois reinicie o painel e confira o agendador.
2. Abra **Configurações → Gamificação → Sistema de XP e Níveis → Loja de XP**. Escolha quem pode resgatar, a conversão e os limites. Ative o XP e a loja e use **Salvar alterações**.
3. Use **Nova recompensa** para cadastrar os itens. Criar, editar, desativar ou arquivar um item tem efeito imediato. O arquivamento preserva o histórico. O estoque total inclui unidades já entregues e reservadas. Deixe o campo vazio para estoque ilimitado ou use zero para esgotá-lo.
4. Em **Crédito inicial**, digite parte do nome, o login ou o ID exato. Selecione a conta sugerida com um clique ou use as setas e Enter. Confira o login e o ID antes de informar o valor inteiro e a justificativa. Editar a busca desfaz a seleção. Cada conta pode receber uma abertura. Reenviar os mesmos dados devolve sucesso sem repetir o crédito. Dados diferentes para a mesma conta geram conflito.
5. Em **Notificações de XP**, ajuste os canais e textos de conclusão, expiração, estorno e falha administrativa. Os avisos internos vêm ligados. Telegram, WhatsApp e Web Push podem ser habilitados separadamente e dependem da configuração e dos destinos disponíveis.

Em **Resgates da loja**, escolha uma sugestão para ver apenas os resgates daquela conta ou digite parte do nome e clique em **Filtrar resgates** para incluir todas as correspondências. O histórico e as métricas usam o mesmo filtro.

A revisão `a47b820cd135`, posterior a `f62c97b1ae03`, acrescenta `reward_items`, `reward_redemptions`, `xp_store_entries` e `coupons.owner_id`. Os cupons anteriores continuam públicos. A migração não converte os saldos antigos. Para reverter a instalação, restaure o backup em conjunto com a versão anterior. O downgrade só é permitido se a loja estiver vazia e não houver cupons privados.

## Saldo e limites

A ativação pelo painel registra `XP_STORE_SINCE` em UTC. A conversão incide sobre novos eventos elegíveis a partir desse instante, após as proteções de XP. Ao reativar a loja, o painel renova esse marco. O padrão é 100%. São aceitos percentuais inteiros de 0 a 1.000. Zero pausa os créditos automáticos. Missões e sequências, conquistas e ajustes positivos têm opções próprias, inicialmente desligadas. Ajustes negativos da progressão não retiram saldo da loja.

O extrato é a fonte do saldo. Cada crédito identifica o evento original, com unicidade por usuário. Para reconstruir o valor de uma conta, some `100 * units + hundredths` em inteiros para todas as suas linhas e divida o total por `100 * 60_000_000` com divisão inteira. Esse é o total de pontos inteiros disponíveis. O restante continua no extrato. A manutenção de XP recalcula apenas a progressão. Se o acúmulo entre temporadas estiver desligado, o fechamento lança o inverso do saldo e das frações na mesma transação que encerra a disputa. Sessões de ciclos anteriores que chegam atrasadas não geram saldo no novo ciclo nesse modo.

| Regra | Aplicação |
| --- | --- |
| Mês calendário | Do primeiro dia à meia-noite até o início do mês seguinte no fuso do painel. Os limites de dias por pessoa e globais somam todos os itens de dias. Zero desativa cada limite. |
| Temporada | Usa o identificador da temporada ativa. Um item com cota sazonal exige uma temporada aberta. |
| Vitalício | Conta todos os resgates do item para a mesma conta. |
| Intervalo | Conta períodos de 24 horas desde o último resgate do item. Continua valendo na troca de mês ou temporada. |

Uma recompensa expirada continua contando para as cotas. Um estorno libera a unidade e a cota. As datas da loja ficam em UTC. Só as contas ativas estão habilitadas por padrão. É possível habilitar assinaturas vencidas e testes separadamente. Bloqueios administrativos, contas removidas e convites pendentes impedem o resgate.

## Benefícios

| Tipo | Dados no catálogo | Comportamento |
| --- | --- | --- |
| `extra_days` | `{"days":3}`, de 1 a 365 dias | Exige vencimento válido. Soma dias a partir do vencimento ou de agora, o que for posterior. Compartilha a trava de acesso com a renovação. Registra o antes e o depois na auditoria e reagenda a expiração. Preserva plano, bibliotecas e permissões. Não cria pagamento nem receita. |
| `extra_screen_temp` | `{"hours":24}`, de 1 a 8.760 horas | Exige acesso vigente e limite base positivo. Soma uma tela ao plano atual. O plano ilimitado permanece ilimitado. O acúmulo vem desligado. O monitor verifica a validade a cada consulta, mesmo com o agendador parado. |
| `discount_coupon` | `{"percent":15,"validity_days":30}`, de 1 a 100% e de 1 a 365 dias | Emite um código aleatório exclusivo para uso único do titular. A validade limita novas cobranças. Um Pix já emitido dentro da validade pode ser confirmado depois dela. A confirmação verifica proprietário e uso na transação do pagamento. |

O titular recupera o código em **Minha conta → Loja de XP → Meus resgates**. O catálogo administrativo de cupons públicos não edita os cupons da loja. A cotação e a cobrança usam o plano contratado mesmo quando há uma tela temporária. Um Pix recebido com divergência de titularidade ou com cupom privado já comprometido fica na fila de revisão financeira, sem aplicação automática do benefício.

## Transação e recuperação

Uma intenção começa em `pending` e passa a `processing`. O SQLite usa `BEGIN IMMEDIATE` antes das leituras. O serviço guarda a chave, a versão e a cópia das condições, valida saldo e cotas e registra débito e estoque. A entrega local é feita em um ponto de salvamento na mesma transação. A conclusão passa a `completed`. Se o banco confirmar o desfazimento da entrega local, a operação passa por `failed` e `refunded`. Há apenas um lançamento de estorno por resgate. Erros que impedem o próprio commit revertem a transação inteira.

A sincronização de vencimento, desbloqueio por expiração e limite remoto ocorre depois do commit. O agendador verifica os registros pendentes a cada minuto e espaça novas tentativas até uma hora. Os processos precisam compartilhar a pasta de configuração, incluindo as travas. Cada nova tentativa lê o estado atual da conta e aplica o limite absoluto ou o job com ID estável. A loja nunca repete a soma de dias. A ativação de uma tela via StreamLimiter começa a contar quando a sincronização é confirmada. Sem o plugin, o próprio painel aplica o limite. Telas e cupons sem uso passam a `expired` na varredura. A normalização do plugin pode atrasar durante indisponibilidade de rede.

Resultados externos incertos ficam pendentes, sem estorno automático. Verifique a conexão com o servidor, o agendador, o estado da conta e a fila em **Resgates da loja**. Evite conceder o benefício manualmente enquanto houver uma tentativa pendente. O histórico mostra o estado atual. Uma repetição da requisição devolve o recibo original, inclusive quando a resposta inicial foi de processamento.

As notificações usam a fila de XP com identidade por resgate, evento e canal. Entregas externas incertas seguem a política de revisão do monitor de XP. As variáveis adicionais são `{reward_name}`, `{redemption_id}`, `{expires_at}` e `{xp_reward}`. O código do cupom fica fora das mensagens e da auditoria. A falha administrativa usa o sino do administrador, o destino administrativo do Web Push, o chat configurado e o telefone do perfil do administrador quando disponível.

## API e teste manual

Use uma sessão autenticada. Envie JSON nas escritas. Os históricos aceitam `page` a partir de 1, com 25 registros por página.

| Rota | Uso |
| --- | --- |
| `GET /api/xp/store` | Saldo, catálogo, prévias e motivos de indisponibilidade |
| `POST /api/xp/store/<id>/redeem` | Cabeçalho `Idempotency-Key` e corpo `{"version":1}` com a versão recebida no catálogo |
| `GET /api/xp/store/redemptions` e `GET /api/xp/store/entries` | Histórico e extrato do próprio titular |
| `GET` e `POST /api/admin/xp/store` | Listar e criar itens |
| `PUT` e `DELETE /api/admin/xp/store/<id>` | Enviar o cadastro completo ou arquivar |
| `GET /api/admin/xp/store/users?q=ana` | Até dez sugestões de conta por nome, login ou ID exato |
| `POST /api/admin/xp/store/credit` | Abertura única com `user_id`, `amount` e `reason` |
| `GET /api/admin/xp/store/redemptions` | Métricas e histórico com filtros `user` (ID selecionado, tem prioridade), `q` (busca livre), `item`, `status`, `start`, `end`. As datas usam AAAA-MM-DD e incluem o último dia. |

1. Em uma conta de teste com assinatura vigente e duas telas, credite 300 XP e cadastre os três tipos por 100 XP cada. Confira o saldo, o nível e o ranking antes de resgatar.
2. Abra um modal e edite o preço em outra sessão. A confirmação deve voltar com HTTP 409 e exigir nova conferência. Restaure o preço.
3. Resgate os dias e confira o vencimento, a auditoria e a ausência de receita. Reenvie o mesmo pedido com a mesma chave. O recibo e o saldo devem permanecer iguais.
4. Resgate a tela, confira o limite efetivo e altere o plano base. Ao expirar, deve restar o plano novo. Verifique o cupom em outra conta e confirme que a cotação é recusada.
5. Compare as métricas, o extrato e os avisos com o histórico do assinante. O XP de progressão e o ranking devem permanecer iguais.

Para a suíte automatizada, execute `pytest tests/test_xp_store.py tests/test_esquema_migrado.py`. Para os testes visuais, use os pré-requisitos de [Chromium do projeto](xp-e-niveis.md#verificação-em-chromium) e execute `pytest tests/test_xp_store_browser.py`. Defina `XP_SCREENSHOTS` para guardar as capturas.
