# VETORML-09 — Homologação operacional e feedback humano

01/12/2026. **Homologação parcial.** O tenant piloto foi identificado. As mudanças de código foram testadas localmente.

## Auditoria e produção

A revisão de `correio.md` em `a748fb1` tratava do WhatsApp do VetorOS e do chat nativo do VetorLeads. O arquivo de trabalho passou a solicitar a VETORML-09. O histórico da VETORML-01 à VETORML-08 foi consultado. Antes da execução, o VetorML estava em `0f541d2`, oito commits à frente de `9ac676a` no GitHub, e o VetorLeads estava em `6d03dee`, três commits à frente de `d1fc9ed`. Ambos tinham zero commits remotos ausentes localmente. As alterações anteriores de correspondência e infraestrutura estavam fora do escopo.

Os containers do VetorLeads estavam em `vetorleads:main-6d03dee`. A API e o worker do VetorML usavam `vetorml-api:0.6.0-825e03f`, com PostgreSQL 17 e pgvector. A partir do VetorLeads, `/health` e `/ready` responderam HTTP 200. A fila Laravel usava banco, com zero jobs pendentes e zero falhas Shadow. A consulta somente leitura ao PostgreSQL encontrou zero credenciais cadastradas no VetorML e um job de ingestão concluído. Não houve deploy, alteração de credenciais, importação retroativa, treinamento ou push nesta execução.

## Alterações e testes

- `gateway/vetorleads/app/Services/Inbox/InboxOrganizer.php` registra `folder_deleted` para exclusões humanas de e-mail e WhatsApp e reconhece restauração a partir da lixeira ou do estado removido. A trilha mantém aplicação de origem, tenant, canal, chave da conversa, ação e data pelo contexto e registro existentes. Exclusão e spam usam eventos distintos.
- `gateway/vetorml/app/vetorml/cli.py` oferece `python -m vetorml.cli classification-metrics --application vetorleads --tenant ID`. A saída JSON mostra volume por canal, intenção e faixa de confiança, inconclusivas, latência média e p95 de classificação, além de contagem de feedback por estado e confiabilidade. O comando usa a credencial administrativa existente e não imprime mensagens. A contagem de confirmações reportadas não é medida de precisão sobre um corpus validado.
- `gateway/vetorml/tests/test_classification.py` valida a agregação e o filtro por aplicação e tenant em PostgreSQL descartável.
- VetorLeads passou em 1.796 testes e 17.442 asserções. VetorML passou em 164 testes na suíte principal e no teste adicional do comando administrativo em uma execução separada. A suíte incluiu classificação e decisões, idempotência, RLS, curadoria e testes de busca com publicação de documentos descartáveis.
- Nenhum commit novo foi gerado. As alterações desta etapa estão nos checkouts locais.

## Evidências operacionais

A amostra persistida de homologação da VETORML-08 tem quatro decisões sintéticas, duas por canal. E-mail registrou orçamento em 32,90 ms e inconclusiva em 711,60 ms. WhatsApp registrou orçamento em 20,50 ms e inconclusiva em 13,60 ms. Cada combinação de canal e intenção tem uma única observação. Existe um feedback aprovado associado a uma decisão e zero pendentes nessa amostra. A exposição de erros e retentativas segue nos eventos operacionais do cliente Shadow, e a profundidade das filas segue nas tabelas do Laravel e em `queue-status`.

| Serviço | CPU | Memória |
|---|---:|---:|
| VetorML API | 0,19% | 558,1 MiB |
| VetorML worker | 0,00% | 547,9 MiB |
| VetorML PostgreSQL | 0,00% | 48,52 MiB |

O banco ocupava 11 MB. O manual oficial do VetorLeads continua publicado como documento 9, versão 1, estado `ready`, com 139 fragmentos. A VETORML-08 testou recuperação com evidências, abstenção e reenvio idempotente no manual publicado. Nesta etapa, a presença e a versão foram reconferidas em produção. A suíte em ambiente descartável cobriu isolamento documental e atualização. Ainda falta repetir a consulta ao manual publicado com uma credencial de teste.

## Piloto

O candidato institucional é o tenant **1** do VetorLeads, ativo, com produto `abrasil` ativo e vinculado a `https://abrasilsistemas.com.br`. O flag de infraestrutura do Shadow está ligado, mas `ShadowClient::authorized(1)` retornou falso. Para aprovar o piloto, a configuração proposta é uma credencial exclusiva do tenant 1, limitada a avaliação Shadow de e-mail e WhatsApp, sem retroatividade, execução de ações, geração ou treinamento. O processamento real aguarda autorização expressa.

## Curadoria e dataset

O exportador existente `export-feedback` filtra por aplicação e tenant e só exporta feedback aprovado, verificado e com texto. A etapa reaproveita os estados de curadoria e o formato de corpus versionado já usado pela avaliação offline. A preparação do corpus operacional continua pendente. A especificação para a próxima implementação é registrar a versão, a janela, o escopo, os critérios de revisão e os hashes do manifesto. O conteúdo bruto fica na origem sob sua política de retenção. Sinais implícitos, feedback explícito e decisões de curadoria mantêm referências próprias. Apenas exemplos aprovados, minimizados e autorizados alimentam o corpus. Fixar a partição por grupos de conversas e duplicatas antes de gerar os conjuntos de treino, validação e teste. É preciso parametrizar a retenção e o descarte por tenant antes do primeiro export operacional.

## Pendências e rollback

A ação de pasta se refere à conversa. Falta persistir um vínculo verificável com a mensagem original, o ID e o trace da decisão e a versão do classificador, tratar decisões atrasadas e explicitar a mensagem-alvo para correção de intenção. O ensaio contínuo com contas de teste de e-mail e WAHA, incluindo indisponibilidade e recuperação, segue pendente. As evidências desta execução cobrem testes automatizados e auditoria dos serviços. A aprovação do tenant piloto é uma etapa independente.

A produção seguiu nas imagens auditadas. Como não houve publicação ou migração, a reversão desta etapa se limita ao diff local dos arquivos listados. Para um deploy futuro, preservar as imagens auditadas e os procedimentos de restauração da [VETORML-08](VETORML-08.md). Em caso de suspensão do piloto, remover a credencial específica do tenant da montagem Shadow e revogar o cliente no VetorML.
