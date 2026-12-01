# VETORML-09.1 — Homologação operacional

**01/12/2026 · Homologação parcial.** O SHA de conteúdo de `correio.md` é `5748f82f49dabfb19b1c6ebb84ec750115bf0c1e`. A execução anterior registrada em `executed.md` era a VETORML-09.

| Critério | Estado | Evidência ou pendência |
|---|---|---|
| Correlação por mensagem | NÃO CONCLUÍDO | O job Shadow gera uma chave por mensagem a partir de tenant, canal e referência. As ações de pasta em `InboxOrganizer.php` mantêm a chave da conversa. Falta persistir o vínculo entre a mensagem escolhida, decisão, versão e ação, reconciliar ações anteriores à classificação e validar correção explícita, concorrência, duplicidade, ordem e isolamento nesse fluxo. |
| E-mail, WhatsApp e indisponibilidade | BLOQUEADO | Para o ensaio de ponta a ponta são necessários um tenant segregado, caixa de e-mail de teste já ligada ao fluxo de recebimento e uma sessão WAHA de teste isolada com número remetente de teste, além de credencial Shadow exclusiva do tenant de teste. A simulação de indisponibilidade deve afetar apenas o fluxo desse tenant. |
| Consulta ao manual de produção e 20 perguntas | CONCLUÍDO | Consultado diretamente o índice PostgreSQL de produção do documento 9. A avaliação lexical abaixo inclui 23 perguntas e suas referências. |
| Busca pela API em produção | BLOQUEADO | Disponibilizar credencial de teste com escopo de tenant, permissão `knowledge:search` e concessão à base do manual para repetir a avaliação no fluxo da API híbrida. |
| Dataset operacional | NÃO CONCLUÍDO | O exportador existente filtra feedback aprovado e verificado por tenant. Ainda faltam minimização do texto, proveniência com versão e referências, manifesto reproduzível e partições sem vazamento entre mensagens da mesma conversa ou duplicatas. Nenhuma exportação de dados reais ou treinamento foi realizada. |
| Indicadores administrativos | NÃO CONCLUÍDO | O teste automatizado da agregação passou. O consumo pontual foi API 0,19% e 558,1 MiB, worker 0,15% e 547,9 MiB, banco 0,00% e 48,72 MiB. Ainda faltam validação de precisão com exemplos revisados e verificação conjunta de pendências, erros e retentativas no fluxo real. |
| Preparação do piloto | CONCLUÍDO | A configuração proposta usa o tenant 1, `abrasilsistemas.com.br`, aplicação `vetorleads`, com credencial exclusiva e permissões de avaliação e classificação. |
| Ativação do piloto | BLOQUEADO | Depende de autorização explícita para o tenant 1, com janela e retenção acordadas. |
| Suítes, divergência e backups | CONCLUÍDO | VetorLeads passou em 1.796 testes e 17.442 asserções. VetorML passou em 165 testes com PostgreSQL descartável. Os dois backups passaram no SHA-256. |
| Commits e imagens candidatas | NÃO CONCLUÍDO | A etapa mantém as alterações prévias locais. A preparação final das imagens e dos commits depende da conclusão das correções de homologação. |

## Manual publicado

A consulta somente leitura usou o índice textual PostgreSQL do documento 9 e o melhor fragmento por `ts_rank`. Os termos foram selecionados manualmente para fins de diagnóstico. O ordinal identifica a referência no documento publicado. Das 17 perguntas operacionais, 11 recuperaram uma seção ou trecho pertinente e 6 retornaram conteúdo parcial ou inadequado. Cinco das seis perguntas ambíguas, fora do escopo ou sobre recursos inexistentes ficaram sem evidência. A pergunta 19 recuperou indevidamente as instruções de cadastro de produtos.

| Nº | Pergunta | Seção recuperada | Ordinal | Avaliação |
|---:|---|---|---:|---|
| 1 | Como configurar a empresa no primeiro acesso? | Primeiro acesso e configuração da empresa | 7 | Seção pertinente |
| 2 | Como cadastrar produtos e serviços? | Pré-requisitos | 21 | Pré-requisito de outro procedimento |
| 3 | Como instalar a extensão AB Prospect? | Pré-requisitos | 33 | Pré-requisito, sem instrução de instalação |
| 4 | Como capturar empresas pelo Google Maps? | Exemplos | 5 | Exemplo de fluxo, sem passos de captura |
| 5 | Como organizar leads captados? | Consulta e organização dos leads captados | 37 | Seção pertinente |
| 6 | Como encaminhar prospects ao CRM? | Encaminhamento de prospects ao CRM | 56 | Seção pertinente |
| 7 | Como importar leads manualmente? | Cadastro e importação manual de leads | 62 | Seção pertinente |
| 8 | Como configurar o funil? | Passo a passo | 137 | Resultado incorreto para a pergunta |
| 9 | Como registrar o valor estimado de uma oportunidade? | Objetivo | 81 | Objetivo, sem procedimento |
| 10 | Como registrar um negócio perdido? | Cuidados | 116 | Resultado incorreto para a pergunta |
| 11 | Onde consulto relatórios comerciais? | Relatórios comerciais | 123 | Seção pertinente |
| 12 | Onde acompanho meu plano e consumo? | Meu plano e consumo | 129 | Seção pertinente |
| 13 | Como instalar o chat no site? | Instalar e atender pelo Chat do Site | 104 | Seção pertinente |
| 14 | Como configurar o WhatsApp da empresa? | Passo a passo | 120 | Trecho operacional pertinente |
| 15 | Onde ficam favoritos e listas? | Filtros, pesquisas, favoritos e listas | 44 | Seção pertinente |
| 16 | Como qualifico um lead? | Qualificação e pontuação comercial | 50 | Seção pertinente |
| 17 | Como registro atividades, notas e follow-ups? | Atividades, notas e follow-ups | 74 | Seção pertinente |
| 18 | Onde vejo o que aconteceu? | SEM EVIDÊNCIA | - | Abstenção adequada |
| 19 | Como ajusto isso? | Passo a passo | 16 | Falso positivo para pergunta ambígua |
| 20 | Qual é a órbita de Tritão em torno de Netuno? | SEM EVIDÊNCIA | - | Abstenção adequada |
| 21 | Como preparar massa folhada? | SEM EVIDÊNCIA | - | Abstenção adequada |
| 22 | Como gerar folha de pagamento no VetorLeads? | SEM EVIDÊNCIA | - | Abstenção adequada |
| 23 | Como emitir passaportes no console? | SEM EVIDÊNCIA | - | Abstenção adequada |

## Versionamento, publicação e reversão

O Git remoto respondeu `9ac676a` para VetorML e `d1fc9ed` para VetorLeads. Os HEADs locais `0f541d2` e `6d03dee` estão oito e três commits à frente, respectivamente. Os arquivos alterados nesta execução são este relatório e `executed.md` na raiz. A preparação não inclui push, deploy ou ativação.

O manifesto em `backups/vetorml08-20261201/SHA256SUMS` validou os dumps `vetorml.pgdump` e `vetorleads.sql.gz`. O procedimento de restauração ensaiado e as imagens de reversão constam na VETORML-08. Para o deploy futuro, fixar as tags aprovadas nos respectivos arquivos Compose e validar com `docker compose config -q`. Na raiz, o comando para substituir exclusivamente os três serviços do VetorLeads é `docker compose up -d --no-deps --no-build --wait vetorleads vetorleads-worker vetorleads-scheduler`. No VetorML, após revisar a necessidade de migração do candidato, o comando para API e worker é `docker compose --env-file .env up -d --no-deps --no-build --wait api worker`.

Após autorização, gerar a credencial no diretório `gateway/vetorml` com `docker compose --env-file .env run --rm --no-deps -T migrate python -m vetorml.cli create-client vetorleads-piloto-1 --application vetorleads --tenant 1 --permission decisions:evaluate --permission classification:classify`. Capturar o segredo em arquivo protegido e seguir o procedimento da VETORML-08 para instalação atômica de `1.token` com modo `0440` e grupo `33`. A ativação deve abranger somente novas mensagens e ficar restrita à observação, classificação e feedback. Para suspender, retirar o marcador `1.token` e executar `disable-client vetorleads-piloto-1` pelo mesmo serviço administrativo. Para reverter as imagens, restaurar as tags auditadas e repetir os comandos de atualização restrita aos serviços.

O ensaio integrado aguarda a indicação do tenant de teste, da caixa de recebimento e da sessão WAHA isolada. A avaliação híbrida aguarda a concessão de busca para esse tenant. A VETORML-10 segue pendente.
