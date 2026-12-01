# VETORML-13 — Expansão do conhecimento centralizado e melhoria da qualidade

01/12/2026. **Implementado e testado. Sem push e sem deploy** (exigem autorização específica para esta execução).
A produção continua com VetorML `0.11.0-53bce2e` (revisão 0007, perfil calibrado), VetorLeads `main-156cdf0`, VetorOS
`main-494134ad` e VetorSales `infra-abrasil-vetorsales:latest` (`401c1e6`). O piloto Shadow não foi alterado (25%, 60/h).

Commits locais: VetorML `24c306c` (código, testes, datasets, scripts) e este registro; VetorLeads `c38b55d`; VetorOS `971a61f8`; VetorSales `248d3d4`.

## 1. Auditoria inicial

| Item | Resultado |
|---|---|
| Produção | VetorML API/worker `0.11.0-53bce2e`, db saudável; uma aplicação cadastrada (`vetorleads`), base 4 `vetorleads-manual` concedida a `vetorleads/platform` e `vetorleads/vetorml08-test`. VetorLeads, VetorOS e VetorSales `healthy`. |
| Repositórios | VetorLeads e VetorML sem pendências próprias (só `correio.md`/`executed.md` do operador). VetorOS e VetorSales em `main`, ponteiros do submódulo na raiz já à frente do commit da raiz (estado anterior a esta etapa). |
| Contrato | `docs/integrations/knowledge-sync.md` (VETORML-11/12) seguido à risca; atualizado nesta etapa. |
| Correção de versões da VETORML-12 | Continua segura: o reenvio único acima da versão remota foi testado contra o VetorML real depois de apagar outbox **e** estado (restore completo), com republicação, concorrência e eventos atrasados (seção 8). |
| Recursos | Nenhum modelo, serviço ou contêiner novo. Piloto Shadow, limites e percentual intocados. |

## 2. Integração com VetorOS e VetorSales

- **Exclusão em massa corrigida.** Os dois importadores usavam `whereNotIn()->delete()`, que não dispara eventos de modelo.
  Agora removem modelo a modelo, na mesma transação da importação, e cada remoção grava o evento de exclusão.
- **Transactional Outbox** (`vetorml_knowledge_outbox` + `vetorml_knowledge_documents`): o evento nasce no `saved`/`deleted`
  do `HelpTopic`, dentro da transação; o job só é despachado após o commit.
- **Identificador estável:** `manual:<aplicação>-manual:<slug>`. Renomear o slug gera exclusão do antigo e upsert do novo.
- **Upsert idempotente** (hash SHA-256 no VetorML) **e idempotência local**: um tópico salvo sem mudança real não gera
  evento. Isso apareceu no VetorSales: o MySQL reordena as chaves da coluna JSON `blocks` e toda reimportação parecia
  alteração; agora o hash do payload é comparado com o último evento ou com o hash sincronizado.
- **Exclusão lógica** no índice remoto (`DELETE …?source_version=N`), **versão monotônica** (`max(id do evento, aplicada + 1)`),
  **proteção contra eventos atrasados** (409 = superado) e **reenvio único após restore** (409 no evento mais recente).
- **Reconciliação e recuperação:** `php artisan vetorml:knowledge-sync --full [--reconcile] [--dry-run]`. O `--full` também
  enfileira a exclusão de documentos sincronizados que não existem mais localmente e recupera um restore de backup.
  `--dry-run` não grava nem envia nada. `--retry-failed` reprocessa falhas. Agendamento a cada minuto quando ligado.
- **Auditoria:** cada evento fica na outbox (operação, status, tentativas, erro), o estado por documento guarda versão,
  hash, id remoto e falhas; os logs registram chave, operação, evento e status HTTP, nunca conteúdo ou token.
- **Formato:** HTML (VetorOS) e blocos (VetorSales) viram Markdown `vetor-knowledge-topic/1` em `ManualTopicPayload`.
  A conversão em Python usada na avaliação gera **o mesmo texto** que a do PHP nos 34 + 17 tópicos.
- **MySQL continua a fonte oficial**; nenhuma aplicação escreve no PostgreSQL.
- **Desligado por padrão** (`VETORML_KNOWLEDGE_SYNC_ENABLED=false`).

## 3. Segurança e isolamento

- **Bases independentes** `vetorleads/platform` (existente), `vetoros/platform` e `vetorsales/platform` (a criar no deploy,
  seção 9), cada uma `scope=application` e concedida só à plataforma da própria aplicação.
- **Credenciais por aplicação e finalidade:** `<app>-manual-sync` (`knowledge:manage/write/read`, não busca) e
  `<app>-assistant-read` (só `knowledge:search`).
- **Testado com PostgreSQL real** (`tests/test_query_understanding.py`): nenhuma credencial lê, lista ou escreve na base de
  plataforma de outra aplicação (404); a busca sem lista de bases nunca devolve base de outra aplicação; credencial
  desativada = 401; concessão revogada = 404 na base.
- **Nas aplicações:** rotas do assistente no grupo `app` (login, acesso do tenant e assinatura ativa); tenant bloqueado não
  chega ao assistente (testado); avaliação útil/não útil só pelo autor; liberação gradual por `VETORML_ASSISTANT_TENANTS`.
- **Cache** por pergunta + revisão do manual (contagem e `updated_at` máximo dos tópicos): qualquer importação, edição ou
  exclusão invalida (testado).
- **Vazamentos:** 0 em todas as avaliações (seção 5) e na integração real.

## 4. Assistente reutilizável

- O VetorML fornece o conhecimento; cada aplicação controla interface, permissões (grupo de rotas), disponibilidade
  (flag e lista de tenants), formatação e avaliação.
- **Mesmas classes nas duas aplicações** (`KnowledgeSync`, `KnowledgeAssistant`, comando, job, modelos, migração,
  `HelpAssistantController`, Form Requests e `resources/js/components/help-assistant.tsx`); o que muda é a configuração e
  `ManualTopicPayload`. Não criei pacote Composer: cada aplicação builda a própria imagem a partir do próprio diretório.
- **Resposta extrativa** a partir da seção do tópico local onde a evidência foi encontrada (VetorOS em HTML tem seções
  numeradas; VetorSales tem subtítulos e passos): resumo, detalhes, passos, trecho de evidência, "Ver tópico completo",
  relacionados e avaliação. Sem evidência: abstenção com sugestões. Falha do VetorML: "indisponível" e a busca comum segue.
- **Interface:** no diálogo de ajuda existente (Ctrl K). Frase com cara de pergunta mostra "Perguntar ao assistente" e Enter
  envia; termos curtos continuam filtrando os tópicos. Skeleton no carregamento, mensagens próprias para 422/429, avaliação
  otimista, alvos de toque de 40 px.
- **Manual convencional independente** do VetorML. **Flags desligadas** (`VETORML_ASSISTANT_ENABLED=false`); nada é ativado
  em produção por esta etapa.
- **Privacidade:** `help_assistant_answers` guarda hash e tamanho da pergunta, tópico, resultado, latência e avaliação.

## 5. Compreensão da linguagem natural (sem IA generativa e sem modelo novo)

Implementado em `app/vetorml/knowledge/query.py`, ligado por `VETORML_SEARCH_QUERY_EXPANSION` (padrão `false`):

- **Normalização do pt-BR informal:** "vc", "pq", "zap/whats/wpp", "msg", "p/", "c/", "OS"/"O.S." e verbo + "os".
- **Correção ortográfica limitada ao vocabulário das bases** consultadas (Damerau-Levenshtein 1, ou 2 a partir de 7 letras;
  palavra que já existe como radical não é corrigida). Vocabulário em cache por processo, invalidado quando os fragmentos
  ativos mudam.
- **Sinônimos por aplicação** (vocabulário de produto em `SYNONYMS`): o grupo vira OR na busca textual e conta como um termo
  na cobertura lexical. Palavra composta ("e-mail") é um grupo só.
- **Pesos de título e palavras-chave** (`VETORML_SEARCH_TITLE_WEIGHT`): cobertura do título ponderada por IDF (termo raro pesa
  mais) e normalizada pelo tamanho do título (estilo BM25F). As aplicações agora enviam `keywords` em `metadata`, e o VetorML
  atualiza os metadados mesmo quando o conteúdo é deduplicado.
- **Expansão controlada:** nenhuma regra por pergunta. Durante a calibração, dois ajustes de conteúdo genérico: o grupo
  "atendimento/conversa/inbox" era largo demais (casava "Atendimento inteligente") e virou "conversa/inbox"; a palavra-chave
  "campanha" saiu de "Listas de envio" (é do tópico de campanhas).

**Datasets separados:**

- calibração `eval/vetorleads-assistant-calib-v2.json` (60 perguntas, manual 1.5), único usado para escolher o perfil;
- avaliação final `eval/vetorleads-assistant-final-v2.json` (90 perguntas novas, nenhuma igual à calibração), escrita antes da
  primeira execução e nunca usada para ajuste;
- regressão `eval/vetorleads-assistant-v1.json` (as 72 anteriores), avaliada sobre o **manual 1.4**, como na VETORML-12;
- vocabulário `eval/vetoros-assistant-v1.json` e `eval/vetorsales-assistant-v1.json` (24 cada, só avaliação).

**Calibração** (perfil escolhido: `exp-w0.02` = perfil publicado + compreensão + peso de título 0,02):

| Perfil | Top-1 | Abstenção | Falsos positivos |
|---|---|---|---|
| atual (produção) | 45,0% | 100% | 11,7% |
| exp-w0.02 | **77,5%** | 100% | 10,0% |
| exp-w0.03 | 77,5% | 100% | 10,0% |
| exp-w0.04 | 75,0% | 100% | 11,7% |
| exp-w0.02 + cobertura lexical 0,66 | 77,5% | 88,2% | 16,7% ✗ |

**Avaliação final e regressão** (mesmas condições; `scripts/assistant-eval.sh`, ambiente descartável):

| Conjunto | Perfil | Top-1 | Abstenção | Falsos positivos | Vazamentos | p50/p95 servidor |
|---|---|---|---|---|---|---|
| Final VetorLeads (90) | atual | 51,7% | 92,3% | 6,7% | 0 | 15,7/21,4 ms |
| Final VetorLeads (90) | **exp-w0.02** | **74,1%** | 92,3% | 11,1% | 0 | 26,1/52,1 ms |
| Regressão v1 (72, manual 1.4) | atual | 59,5% | 95,8% | 6,9% | 0 | 14,2/19,4 ms |
| Regressão v1 (72, manual 1.4) | exp-w0.02 | 71,4% | 91,7% | 8,3% | 0 | 21,5/28,5 ms |
| VetorOS (24) | atual | 72,2% | 83,3% | 16,7% | 0 | 18,2/28,2 ms |
| VetorOS (24) | exp-w0.02 | 94,4% | 66,7% | 12,5% | 0 | 20,9/25,3 ms |
| VetorSales (24) | atual | 58,8% | 85,7% | 20,8% | 0 | 14,4/17,2 ms |
| VetorSales (24) | exp-w0.02 | 70,6% | 85,7% | 12,5% | 0 | 16,6/22,0 ms |

Por categoria no conjunto final (exp-w0.02 × atual): diretas 17/18 × 17/18, sinônimos 9/14 × 7/14, erros ortográficos
10/12 × 5/12, informais 7/14 × 1/14. A VETORML-12 registrou 64,3% no v1 para o perfil calibrado; a reexecução de hoje nas
mesmas condições deu 59,5%, e a comparação acima usa as duas medições do mesmo dia.

**Critérios** (top-1 ≥ 80%, abstenção ≥ 80%, falsos positivos ≤ 15%, vazamentos 0, p95 ≤ 300 ms): o perfil novo cumpre
abstenção, falsos positivos, vazamentos e latência no conjunto final, mas **não atinge 80% de top-1 (74,1%)**. Pela regra do
correio, **o perfil seguro publicado continua** (expansão desligada). O ganho fica disponível por flag para uma decisão
posterior. Os 3 conjuntos pequenos de VetorOS/VetorSales são indicativos (24 perguntas), não critério.

**Limitações observadas:** linguagem muito informal sem termo do produto ("fechei negócio, onde marco?", "quero começar do
zero") continua em abstenção; disputas entre tópicos vizinhos (qualificação × encaminhamento ao CRM, listas × campanhas)
dependem da ordenação por fragmento; perguntas "restritas" respondidas com o tópico público correspondente ("leads do
tenant 2" → Leads captados) contam como falso positivo, mas nenhum conteúdo de outra base apareceu.

## 6. Manual do VetorLeads (revisão 1.5)

Auditei as telas, rotas e serviços reais e acrescentei 8 tópicos (31 no total), sem documentar nada inexistente:

| Tópico | Base da auditoria |
|---|---|
| Jornada comercial: da captura à venda concluída | menu da aplicação, `SaleStages` (aceite, contratação, aguardando pagamento, pagamento confirmado) |
| Criação de propostas comerciais | `proposals/form.tsx`, política de desconto e aprovação |
| Envio, aceite e recusa de propostas | `proposals/show.tsx`, `ProposalLifecycle` (link, revogação, nova versão) |
| Listas de envio por e-mail | `emails/lists/*`, elegibilidade, impedidos, limite de 300 resultados |
| Envio de campanhas para uma lista | lotes, intervalo, limite, autorização, pausa, descadastro em cada e-mail |
| Central de mensagens | canais WhatsApp, e-mail e Chat do Site, filtros, vínculo com CRM, follow-up, oposição |
| Arquivadas, spam e lixeira | pastas e ações, retenção de 30 dias, exclusão definitiva só por administradores |
| Integrações | SMTP/IMAP, WhatsApp, Chat do Site, AB Prospect, token do VetorSales, Automações/n8n |

Prospecção já estava coberta (preparação, extensão, Google Maps, análise em lote). Os novos tópicos ganharam links de ação
em `TopicLinks` (rota existente e middlewares verificados) e entram no VetorML pela sincronização assim que o RootAdmin
importar o manual 1.5. Testes do manual atualizados para 31 tópicos.

## 7. Central de conhecimento

`python -m vetorml.cli knowledge-stats [--application X] [--days 30] [--json]`, por aplicação: bases, concessões, tópicos
ativos/não indexados/excluídos, última sincronização, versões aplicadas, maior `source_version`, trabalhos pendentes e com
falha, buscas, respondidas, abstenções e latência p50/p95. Sem perguntas nem conteúdo. Avaliações positivas e negativas
ficam nas aplicações (`SELECT helpful, count(*) FROM help_assistant_answers GROUP BY helpful;`). Consumo de recursos:
`docker stats` dos serviços (seção 10). Nenhuma interface gráfica nova.

## 8. Testes

| Suíte | Resultado |
|---|---|
| VetorML completa (`scripts/test.sh`, pgvector real e descartável) | **191 passed** (9 novos em `test_query_understanding.py`) |
| VetorOS completa (SQLite em memória, imagem de produção) | **953 passed**, 2 skipped (um é a integração real, que roda por script) |
| VetorSales completa (MySQL 8.4 descartável) | **539 passed**, 1 skipped, 2 failed **não relacionados**: foto de perfil (GD da imagem sem JPEG, conhecido) e `MobileAppApiTest` (pedido criado "1 dia atrás" cai em novembro quando a suíte roda em 01/12; depende da data) |
| VetorLeads completa (`vetorleads-test:php-gd`) | **1828 passed**, 1 skipped; a única falha (contagem fixa de 23 tópicos em `HelpCenterTest`) foi corrigida para 31 e reexecutada: 19 passed |
| Novos nas aplicações | VetorOS e VetorSales: 7 de sincronização + 6 do assistente cada; VetorLeads: integridade dos links de ação |
| Pint, tsc, ESLint, Prettier | Sem erros nos arquivos alterados |
| Integração real VetorOS → VetorML | 1 passed (29 asserções) |
| Integração real VetorSales (MySQL) → VetorML | 1 passed (29 asserções) |

**Integração real com MySQL e PostgreSQL descartáveis** (`scripts/platform-sync-it.sh`, perfil de busca publicado): importação
inicial; remoção do tópico órfão modelo a modelo; reimportação idempotente (nenhum evento novo); edição (só o tópico editado
ganha versão); restore completo do MySQL (outbox e estado apagados → reenvio acima da versão remota); `--full --dry-run` e
`--full --reconcile`; indisponibilidade (evento pendente e entregue quando o VetorML volta); assistente respondendo do tópico
local; pergunta sobre o conteúdo de outra aplicação = abstenção; credencial de sincronização sem acesso à base de outra
aplicação (404); credencial revogada = assistente indisponível com a ajuda comum funcionando. Resultado no banco: um documento
ativo por tópico, 0 fragmentos fora da versão atual, 0 `external_id` duplicados, 0 trabalhos com falha, token ausente dos logs.

## 9. Publicação (requer autorização) e reversão

Imagens candidatas (já construídas, nenhuma em uso): `vetorml-api:0.13.0-24c306c`, `vetorleads:main-c38b55d`, `vetoros:main-971a61f8` e `vetorsales:main-248d3d4` (geradas com `git archive` do commit, sem sobrescrever tags em uso).

1. **VetorML** (sem migração; comportamento da busca inalterado com a expansão desligada):
   - `scripts/backup.sh`; copiar `.env` para `.env.bak-pre-vetorml13`; `VETORML_TAG=0.13.0-24c306c`;
     `docker compose --env-file .env up -d --no-deps api worker`.
   - Aplicações e bases: `cli add-application vetoros --name VetorOS`, `cli add-application vetorsales --name VetorSales`,
     `cli create-base vetoros-manual --name "Manual VetorOS" --scope application --application vetoros` (idem `vetorsales`),
     `cli grant-base <id> --application <app> --tenant platform`.
   - Credenciais: `cli create-client <app>-manual-sync --application <app> --tenant platform --permission knowledge:manage
     --permission knowledge:write --permission knowledge:read` e `cli create-client <app>-assistant-read --application <app>
     --tenant platform --permission knowledge:search`. Tokens em `volumes/vetorml-knowledge-<app>/{sync,assistant}.token`,
     0440 `root:www-data`, montados só leitura em `/run/vetorml-knowledge` nos três serviços da aplicação.
2. **VetorOS** (`vetoros:main-971a61f8`) e **VetorSales** (`vetorsales:main-248d3d4`; fixar no override para os três serviços, como VetorLeads e VetorOS): backup do MySQL; tag de rollback; build de app, worker e
   scheduler; `php artisan migrate --force` (3 tabelas novas, nada alterado); no override: `VETORML_KNOWLEDGE_SYNC_ENABLED:
   "true"`, `VETORML_KNOWLEDGE_URL: http://vetorml-api:8000`, `VETORML_KNOWLEDGE_TOKEN_FILE:
   /run/vetorml-knowledge/sync.token`, `VETORML_KNOWLEDGE_BASE_ID: "<id>"`; `up -d --no-deps` nos três serviços. Depois
   `php artisan vetorml:knowledge-sync --full --dry-run` e `--full`. **O assistente continua desligado**; para um piloto:
   `VETORML_ASSISTANT_ENABLED: "true"`, `VETORML_ASSISTANT_TOKEN_FILE: /run/vetorml-knowledge/assistant.token`,
   `VETORML_ASSISTANT_TENANTS: "<ids>"`.
3. **VetorLeads** (`vetorleads:main-c38b55d`, sem migração): build, `up -d --no-deps`, importar o manual 1.5 em Administração →
   Manual de ajuda e rodar `php artisan vetorml:knowledge-sync --full` (envia os 8 tópicos novos e atualiza as palavras-chave
   dos existentes por deduplicação).
4. **Validação:** `cli knowledge-stats`; `php artisan vetorml:knowledge-sync` (estado) em cada aplicação.
5. **Opcional, só com decisão explícita:** perfil de compreensão (`VETORML_SEARCH_QUERY_EXPANSION=true`,
   `VETORML_SEARCH_TITLE_WEIGHT=0.02`) com `up -d --no-deps api`. Vale para todas as aplicações.

**Reversão:**

- Imediata: `VETORML_KNOWLEDGE_SYNC_ENABLED=false` (e assistente `false`) e `up -d --no-deps` nos três serviços.
- Código: voltar a tag anterior (VetorOS `main-494134ad`, VetorSales `infra-abrasil-vetorsales{,-worker,-scheduler}:latest` (marcar `:rollback-401c1e6` antes), VetorLeads `main-156cdf0`,
  VetorML `0.11.0-53bce2e` via `.env.bak-pre-vetorml13`); `migrate:rollback --step=1` remove só as 3 tabelas novas
  (no VetorLeads não há migração).
- VetorML: `cli revoke-base <id> --application <app> --tenant platform`, `cli disable-client <app>-manual-sync` e
  `<app>-assistant-read`. Os documentos ficam na base sem concessão; nada é lido.

## 10. Consumo de infraestrutura

| Componente | Consumo |
|---|---|
| VetorML API | ~530 MiB de RSS (igual à 0.11), CPU ociosa fora das buscas; vocabulário em cache por processo (KB) |
| VetorML worker | 556 a 741 MiB com o modelo carregado; reindexação só do tópico alterado |
| PostgreSQL | ~45 MiB no ambiente de avaliação (31 + 34 + 17 tópicos) |
| Latência do perfil novo | p95 de servidor de 21 → 52 ms no conjunto final (2 consultas extras de vocabulário), longe dos 300 ms |
| Aplicações | 1 linha por evento na outbox (retenção de 30 dias) e 1 por pergunta; nenhum serviço novo |

## 11. Riscos e pendências

- **Pertinência abaixo de 80%** mesmo com o perfil novo (74,1% no final). Próximos passos: agregar a ordenação por documento
  (hoje cada fragmento compete sozinho) e ampliar palavras-chave do manual com termos reais de usuários, a partir dos
  registros de abstenção (só hash; exige uma política para guardar perguntas, que esta etapa não criou).
- **Push e deploy** dependem de autorização. Até lá, as bases `vetoros/platform` e `vetorsales/platform` não existem em
  produção.
- **Links de ação** no VetorOS e no VetorSales: o assistente abre o tópico; links para telas internas ficam para quando
  houver um mapa revisado de rotas e papéis (no VetorLeads já existem).
- **Conjuntos do VetorOS e do VetorSales** são pequenos (24); antes de ligar o assistente nessas aplicações, criar
  calibração e avaliação final próprias como no VetorLeads.
- O ponteiro dos submódulos VetorOS e VetorSales na raiz já estava à frente do último commit da raiz antes desta etapa.

## 12. Errata (VETORML-14, 01/12/2026): estado real da produção

Conferido nos containers em 01/12/2026, depois das ativações autorizadas do mesmo dia:

- **Perfil de busca:** a expansão de consulta, a correção ortográfica e o peso de título 0,02 estão **ligados** no
  VetorML (`.env`). Isso vale apesar do top-1 de 74,1%, abaixo do critério de 80%. O trecho "o perfil seguro
  publicado continua" descreve o momento do deploy, não o estado atual. Reversão: `.env.bak-pre-query-expansion`.
- **Assistentes do VetorOS e do VetorSales:** **ligados** para todos os tenants, com sincronização ativa nas bases
  5 e 6. O item "continuam desligados" das pendências está superado. Reversão:
  `docker-compose.override.yml.bak-20261201-assistant-os-sales`.
