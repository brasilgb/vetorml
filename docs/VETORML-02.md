# VETORML-02 — Base de conhecimento centralizada e busca semântica

Data: 30/11/2026. **Resultado: entregue, testado e em execução privada na VPS** (imagem `vetorml-api:0.2.0`, schema
`0002_knowledge`). Commit local no repositório `gateway/vetorml`; **sem push** e **sem alterar o ponteiro do
submódulo** na infra (exigem autorização).

## 1. Auditoria inicial

| Item | Estado encontrado |
|---|---|
| Git `gateway/vetorml` | `main` limpo em `9ac676a` (VETORML-01) |
| Containers | `vetorml-db-1` e `vetorml-api-1` healthy, imagem `0.1.0` |
| Migrations | `0001_foundation (head)` |
| Testes VETORML-01 | 19 aprovados (continuam na suíte atual) |
| Consumo antes | API 64 MiB / 0,2% CPU; banco 38 MiB |
| Backup | `backups/daily/20261130/vetorml.pgdump` gerado e **restaurado em banco descartável** (`scripts/restore-test.sh`): revisão, extensão, aplicações e distância vetorial conferidas. Cópia pré-migração: `backups/vetorml_pre_0002_20261130.pgdump` (sha256 `04679a36…`). |

Nada fora do projeto Compose `vetorml` foi alterado: compose global, override, Nginx, `.env` da infra e demais
containers intactos. A API continua sem porta publicada e sem rota no proxy.

## 2. Arquitetura implementada

```
 consumidor (ex.: VetorLeads)            projeto Compose "vetorml"
 ──────────────────────────             ┌──────────────────────────────────────────────────────────────┐
 POST /v1/knowledge/documents ─────────▶ api (FastAPI, 1 processo, modelo carregado 1×)               │
   Bearer + X-Tenant-ID                 │   valida formato/tamanho → grava versão (bytea) + trabalho  │
 POST /v1/knowledge/search ────────────▶│   busca: embedding da pergunta + SQL híbrido               │
                                        │                     │                                        │
                                        │            vetorml-db-1 (PostgreSQL 17 + pgvector, RLS)      │
                                        │                     ▲  fila: knowledge_ingestion_jobs        │
                                        │ worker (rede interna, sem saída) ── FOR UPDATE SKIP LOCKED   │
                                        │   extração em subprocesso isolado → normalização →          │
                                        │   fragmentos → embeddings (ONNX) → troca atômica de versão   │
                                        └──────────────────────────────────────────────────────────────┘
```

Pipeline (`app/vetorml/knowledge/`): `formats.py` (detecção/validação barata na API) → `extract.py` (TXT, Markdown,
PDF com texto, HTML, DOCX, JSON; preserva títulos, seções e páginas) → `chunking.py` (normalização Unicode/hifenização,
fragmentos de até 160 palavras por seção/página com sobreposição de 30) → `embeddings.py` (`EmbeddingProvider` +
`OnnxEmbeddingProvider`) → `pipeline.py` (persistência idempotente) → `search.py` (busca híbrida).

**Fila persistente no PostgreSQL** (sem nova infraestrutura): reserva com `FOR UPDATE SKIP LOCKED` e *lease*
(`locked_until`, 15 min). Se o container cair, o lease vence e o trabalho é retomado; o reprocessamento apaga e regrava
os fragmentos da versão na mesma transação que a ativa, então a busca nunca vê estado parcial. Falha transitória:
nova tentativa com espera exponencial (30 s, 60 s…) até `max_attempts` (3). Falha do documento (sem texto, inválido,
estouro de limite): falha definitiva sem nova tentativa. No máximo um trabalho pendente por documento e tipo (índice
único parcial), o que torna `reindex` e reenvios idempotentes.

**Versionamento e deduplicação**: o mesmo `external_id` com conteúdo novo cria a versão N+1; enquanto ela não fica
pronta a busca continua servindo a versão anterior; ao ativar, as versões antigas viram `superseded` (o conteúdo
original fica guardado) e seus fragmentos saem do índice. Conteúdo idêntico (SHA-256) ao da versão atual devolve
`200 deduplicated=true` sem reprocessar; sem `external_id`, o mesmo conteúdo na mesma base é tratado como o mesmo
documento.

**Exclusão**: lógica e imediata (`deleted_at`; some da busca na hora); a remoção física dos fragmentos é feita pelo
worker (trabalho `purge`). Documento e versões ficam para auditoria. A API não tem privilégio de `DELETE`.

## 3. Modelo de embeddings

Medição no corpus fictício (26 fragmentos, 32 perguntas com resposta + 6 sem resposta), CPU AMD EPYC 9354P,
2 threads, só busca vetorial:

| Modelo | Artefato | Hit@1 | Hit@3 | MRR@5 | Consulta p50/p95 | Carga | RSS pico |
|---|---|---|---|---|---|---|---|
| multilingual-e5-small | fp32 (470 MB) | 0,875 | 1,000 | 0,932 | 9,7 / 11,9 ms | 6,4 s | 1175 MB |
| **multilingual-e5-small** | **int8 (118 MB)** | **0,875** | **1,000** | **0,938** | **6,1 / 7,5 ms** | **1,2 s** | **637 MB** |
| paraphrase-multilingual-MiniLM-L12-v2 | fp32 | 0,812 | 0,969 | 0,888 | 6,8 / 8,3 ms | 2,2 s | 1174 MB |
| paraphrase-multilingual-MiniLM-L12-v2 | int8 | 0,812 | 0,969 | 0,883 | 5,7 / 6,9 ms | 1,2 s | 639 MB |

**Selecionado: `intfloat/multilingual-e5-small`, ONNX quantizado int8** (`onnx/model_qint8_avx512_vnni.onnx`).
- Melhor recuperação em pt-BR; janela de 512 tokens (o MiniLM trunca em 128, menor que os fragmentos).
- int8 mantém a qualidade do fp32, carrega 5× mais rápido e usa metade da memória (ganho comprovado, por isso adotado).
- Licença **MIT** (uso comercial permitido). 384 dimensões. Prefixos `query:`/`passage:` aplicados.
- Fixado por revisão `614241f622f53c4eeff9890bdc4f31cfecc418b3` e SHA-256 do ONNX (`dd476dd0…`) e do tokenizer
  (`0b44a9d7…`); baixado no build (`ADD --checksum`) e conferido de novo ao carregar. Sem PyTorch, sem GPU, sem API
  externa: `onnxruntime 1.32.0` + `tokenizers 0.23.3`.
- Registrado em `embedding_models` (nome, revisão, artefato, SHA-256, dimensão, licença). Cada fragmento guarda o
  modelo que o gerou; um gatilho recusa vetor com dimensão diferente da do modelo; a busca só compara vetores do
  modelo ativo; API e worker se recusam a operar se o modelo carregado não for exatamente o ativo.
- O modelo é carregado **uma vez por processo** em apenas dois processos: API (1 processo uvicorn, 1 thread ONNX,
  só perguntas) e worker (2 threads, lotes de 8). Migração/CLI não carregam o modelo.
- Observação: ~250 MB do RSS é o tokenizer (vocabulário de 250 mil termos), não o modelo.

**Troca futura de modelo**: registrar o novo modelo em `embedding_models`, ativá-lo (há índice único para um só
ativo), publicar imagem com o novo artefato e `python -m vetorml.cli reindex-all`. Vetores antigos e novos nunca se
misturam na busca.

## 4. Estrutura de banco (migração `0002_knowledge`)

| Tabela | Conteúdo |
|---|---|
| `embedding_models` | modelos registrados; um único `active` |
| `knowledge_bases` | `scope` global/application/tenant, dono (aplicação/tenant), slug, nome |
| `knowledge_base_grants` | concessão explícita de leitura de base global/de aplicação a uma aplicação (todos os tenants ou um) |
| `knowledge_documents` | título, origem, `source_uri`, `external_id`, status, versão atual/última, metadados JSONB, exclusão lógica |
| `knowledge_document_versions` | versão, checksum SHA-256, formato, tamanho, conteúdo original (bytea), status, erro, nº de fragmentos, modelo |
| `knowledge_chunks` | fragmento, seção, página, contexto, `embedding vector`, modelo, `tsv` gerado (FTS) |
| `knowledge_ingestion_jobs` | fila: tipo (ingest/reindex/purge), status, tentativas, lease, erro curto, resultado |
| `knowledge_search_logs` | métricas de busca: **hash SHA-256 da pergunta** (nunca o texto), tamanho, contagem, similaridade, latência |
| `knowledge_audit_log` | auditoria de criação de base, envio, reindexação, exclusão, concessões e trabalhos |

Também: coluna `api_clients.permissions` (`knowledge:read|write|manage|search`), extensão `unaccent` e configuração
de busca `vetorml.pt_unaccent` (português com stemming e sem acentos), papel `vetorml_worker`.

**Índices**: GIN em `tsv`; `(knowledge_base_id, embedding_model_id) WHERE active`; únicos de slug por dono, de
`external_id` por base (documentos não excluídos) e de trabalho pendente por documento/tipo; índice de reserva da fila.

**Busca vetorial exata (sem HNSW) nesta etapa** — decisão justificada: com milhares de fragmentos a varredura exata
custa poucos milissegundos (medido: 10–25 ms no banco, incluindo a parte textual), tem recall de 100% e aplica os
filtros de tenant/base antes do ranking (HNSW filtra depois e pode devolver menos resultados). A coluna não fixa a
dimensão (permite trocar de modelo); quando o volume passar de ~100 mil fragmentos ativos, criar índice parcial por
modelo, por exemplo:
`CREATE INDEX CONCURRENTLY … USING hnsw ((embedding::vector(384)) vector_cosine_ops) WHERE embedding_model_id = 1 AND active;`
com `hnsw.iterative_scan = relaxed_order` (pgvector 0.8) para manter os filtros.

## 5. Busca híbrida

Uma consulta SQL combina: (a) vetorial por cosseno (`<=>`) nos fragmentos elegíveis; (b) textual com `ts_rank_cd`
usando os lexemas da pergunta em OU; filtros por bases legíveis (tenant + concedidas) ou pelas bases pedidas;
somente versão atual, documento não excluído e modelo ativo. A ordenação usa **Reciprocal Rank Fusion** (k = 60).
Modos: `hybrid` (padrão), `vector`, `text`.

**Evidência** (similaridade não é probabilidade): um fragmento só conta como evidência se a similaridade de cosseno
for ≥ 0,86, ou ≥ 0,83 com cobertura lexical ≥ 34% dos termos da pergunta. Sem evidência, a resposta traz
`no_evidence: true`, `results: []` e mensagem explícita. `include_below_threshold: true` devolve os candidatos
fracos marcados `evidence: false`. Limiares calibrados no conjunto de avaliação (no e5 as similaridades ficam
comprimidas entre 0,80 e 0,90; maior similaridade entre as perguntas sem resposta: 0,853) e configuráveis por
variável de ambiente.

## 6. API interna e exemplos cURL

Todas as rotas exigem `Authorization: Bearer vml_…`, `X-Tenant-ID` concedido à credencial e a permissão indicada.
Base: `http://vetorml-api:8000` (só a partir da `infra-abrasil-network`).

| Rota | Permissão | Retorno |
|---|---|---|
| `POST /v1/knowledge/bases` | manage | 201 base de tenant ou da aplicação (global só pela CLI); 409 slug repetido |
| `GET /v1/knowledge/bases` | read | bases legíveis + administradas, com `readable`/`writable` |
| `POST /v1/knowledge/documents` | write (manage para base de aplicação) | 202 documento + trabalho; 200 se duplicado; 413/422 |
| `GET /v1/knowledge/documents/{id}` | read | documento, aplicação, escopo, versões, checksum, status, metadados |
| `GET /v1/knowledge/jobs/{id}` | read | estado do trabalho, tentativas, erro curto, resultado |
| `POST /v1/knowledge/documents/{id}/reindex` | write | 202; idempotente |
| `DELETE /v1/knowledge/documents/{id}` | write | exclusão lógica + trabalho `purge`; idempotente |
| `POST /v1/knowledge/search` | search | fragmentos, documento, versão, seção/página, pontuações, base, tempos |

Recursos de outro escopo devolvem 404 (não revelam existência). Endpoints da VETORML-01 inalterados.

```sh
T="Authorization: Bearer $TOKEN"; X="X-Tenant-ID: 42"; API=http://vetorml-api:8000/v1/knowledge

curl -s -X POST $API/bases -H "$T" -H "$X" -H 'Content-Type: application/json' \
     -d '{"slug":"manuais","name":"Manuais do tenant","scope":"tenant"}'

curl -s -X POST $API/documents -H "$T" -H "$X" \
     -F knowledge_base_id=1 -F external_id=manual-funil -F source=manual \
     -F 'metadata={"categoria":"funil"}' -F file=@manual.pdf

curl -s $API/jobs/1 -H "$T" -H "$X"
curl -s $API/documents/1 -H "$T" -H "$X"
curl -s -X POST $API/documents/1/reindex -H "$T" -H "$X"
curl -s -X DELETE $API/documents/1 -H "$T" -H "$X"

curl -s -X POST $API/search -H "$T" -H "$X" -H 'Content-Type: application/json' \
     -d '{"query":"Por quanto tempo vale o link para trocar a senha?","top_k":3}'
```

Resposta de busca (resumida, medida em produção):

```json
{"no_evidence": false, "message": null, "mode": "hybrid", "candidates": 26,
 "results": [{"content": "O link de redefinição é enviado para o e-mail cadastrado e expira em 30 minutos.",
   "source": {"title": "Política de senhas e acesso — ABrasilSistemas", "version": 1,
              "section": "Política de senhas e acesso > Redefinição de senha", "page": null},
   "score": 0.032787, "vector_similarity": 0.8983, "lexical_coverage": 0.5, "evidence": true}],
 "model": {"name": "multilingual-e5-small", "revision": "614241f6…", "dimension": 384},
 "timings_ms": {"embedding": 7.4, "database": 22.5, "total": 37.0}}
```

## 7. Segurança

- **Autorização na aplicação**: credencial → aplicação; `X-Tenant-ID` precisa estar concedido; permissões
  granulares por credencial. Base de tenant: só o próprio tenant. Base de aplicação: escrita com `manage`; leitura
  só com concessão. Base global: escrita só pela CLI; leitura só com concessão (`grant-base`).
- **Row-Level Security** como segunda barreira: a API fixa `vetorml.application`/`vetorml.tenant_id` por transação
  (`set_config` local); sem isso não enxerga nenhuma linha. As políticas impedem a API de criar base global e de
  ler/gravar fora das bases acessíveis, mesmo com SQL errado na aplicação (testado).
- **Privilégios separados**: `vetorml_migrator` (dono, DDL, CLI); `vetorml_api` (lê catálogo, cria bases/documentos/
  versões/trabalhos, atualiza só colunas de estado do documento; sem `DELETE`, sem DDL, sem escrever em
  `applications`/`api_clients`); `vetorml_worker` (atualiza versões/trabalhos, grava e apaga fragmentos; não cria
  bases nem credenciais; só na rede interna, sem saída).
- **Entrada não confiável**: limite de 10 MB (Content-Length conferido antes de ler e leitura limitada), 64 KB nas
  demais rotas; formato validado (assinatura PDF, ZIP do DOCX, UTF-8, JSON); DOCX com no máximo 2000 entradas,
  64 MB descompactados e razão 200:1; XML via `defusedxml` (bloqueia entidades); HTML sem script/style/iframe;
  PDF ≤ 500 páginas, sem senha; até 2 milhões de caracteres e 5000 fragmentos; extração em processo separado com
  `RLIMIT_AS` 768 MB, limite de CPU e tempo de 60 s. Nada do documento é executado ou interpretado como instrução.
- **Rate limiting** por credencial (busca 120/min, escrita 30/min, leitura 300/min; 429 + `Retry-After`).
- **Auditoria** em `knowledge_audit_log`; logs sem conteúdo de documento, sem perguntas, sem tokens (conferido: 0
  ocorrências de `vml_`/`password` nos logs). Erros de trabalho guardam só mensagem curta ou tipo da exceção.
- Hardening dos containers mantido: usuário 10001, rootfs somente leitura, `cap_drop: ALL`, `no-new-privileges`.

## 8. Infraestrutura

- Serviço novo **`worker`** (mesma imagem, `python -m vetorml.worker`): só rede `vetorml_internal`, 2 CPUs,
  1,5 GiB, healthcheck por heartbeat, `stop_grace_period` 60 s (termina o trabalho atual no SIGTERM).
- API: limite de memória de 512 MiB → **1 GiB** (modelo + tokenizer), `/tmp` 64 MB para uploads multipart.
- Segredo novo `secrets/vetorml_worker_password`; papel criado em banco existente por `scripts/create-worker-role.sh`
  (idempotente; senha via stdin) e no `db-init` para instalações novas.
- Imagem `0.1.0` (271 MB) preservada para rollback; `0.2.0` = 757 MB (modelo de 118 MB + onnxruntime/numpy).
- Volume, backups e segredos existentes preservados. Compose global, Nginx e outros containers não alterados.

**Consumo medido** (`docker stats`):

| Momento | API | Worker | Banco |
|---|---|---|---|
| Antes (0.1.0) | 64 MiB, 0,2% | — | 38 MiB |
| Ocioso após deploy | 512–525 MiB, 0,2% | 481–535 MiB, 0% | 32–36 MiB |
| Pico durante indexação + busca | 539 MiB, 43% | 587 MiB, 134% | 48 MiB, 31% |

Na homologação em produção (aplicação temporária `smoke-ml02`, removida ao final): 7 documentos nos 6 formatos,
26 fragmentos, **17 s** de ponta a ponta. A maior parte é a partida do subprocesso de extração (~1,3 s por documento,
preço do isolamento); embeddings de 30 a 105 ms por documento. Busca pela rede da infra: **p50 15 ms, p95 21 ms**
(40 consultas).

## 9. Testes

`./scripts/test.sh`: PostgreSQL 17 + pgvector reais, descartáveis (rede `--internal`, sem volume), migração aplicada
do zero, **modelo real** e worker real, container de teste somente leitura. **75 aprovados, 0 falhas.**

| Área | Cobertura |
|---|---|
| Ingestão | os 6 formatos ponta a ponta; seções, títulos e páginas; scripts HTML descartados; JSON FAQ/genérico |
| Deduplicação / versionamento | mesmo conteúdo (com e sem `external_id`); v2 substitui v1; busca serve v1 até v2 ficar pronta |
| Reindexação | idempotente (um trabalho pendente), contagem estável |
| Exclusão | some da busca na hora; `purge` remove os fragmentos; versões preservadas; idempotente |
| Recuperação | lease vencido (container "morto") → retomado, `attempts = 2`, sucesso |
| Falhas | transitória → `queued` com backoff e sucesso depois; PDF sem texto → falha definitiva em 1 tentativa |
| Busca | semântica pt-BR, textual sem acentos, híbrida, filtro por base, ausência de evidência |
| Isolamento | tenant×tenant, aplicação×aplicação, base alheia → 404, RLS em SQL direto |
| Permissões | 401/403/422 por permissão, tenant e formato; global só leitura; `write` sem `manage` |
| Limites | 413 por tamanho, 422 por formato, zip bomb, bomba de entidades XML, 429 com `Retry-After` |
| Banco | API sem `DELETE`, RLS barra base global, logs sem texto da pergunta, auditoria |
| Regressão VETORML-01 | 19 testes originais (health, ready, contrato, auth 200/401/403/422, papel só leitura) |
| Rollback de schema | `downgrade 0001_foundation` preserva credenciais; `upgrade head` volta limpo |
| Backup/restauração | `restore-test.sh` antes (`0001`) e depois (`0002`) da migração: ok |

### Qualidade da recuperação em português (pela API, corpus fictício `eval/`)

| Modo | Hit@1 | Hit@3 | MRR@5 | Com resposta marcadas "sem evidência" | Sem resposta corretamente "sem evidência" |
|---|---|---|---|---|---|
| **hybrid** | 0,875 | **1,000** | 0,927 | 3 / 32 | **6 / 6** |
| vector | 0,875 | 1,000 | 0,932 | 3 / 32 | 6 / 6 |
| text | 0,781 | 0,906 | 0,845 | 8 / 32 | 6 / 6 |

Erros no top-1 (todos acertam no top-3): perguntas com paráfrase forte ("nota de cada contato" → pontuação;
"repartidos entre a equipe" → distribuição; "baixar em Excel" → exportação; "errei a senha várias vezes" →
bloqueio). A calibração é conservadora: prefere declarar ausência de evidência a devolver trecho errado.

## 10. Limitações

- Corpus de avaliação pequeno (7 documentos, 38 perguntas): os limiares precisam ser recalibrados com o conteúdo real
  (`eval/` é reproduzível; basta trocar o corpus e as perguntas).
- No modo híbrido, perguntas muito parafraseadas podem cair abaixo do limiar (3 de 32 no corpus).
- Rate limiting em memória, por processo (efetivo com 1 processo uvicorn; com mais processos, vale por processo).
- Sem OCR (PDF escaneado falha com mensagem clara), conforme pedido. DOCX: parágrafos, títulos e tabelas (sem
  cabeçalho/rodapé/notas). TXT: títulos só por numeração ("1. Título") ou linha em maiúsculas.
- Cada extração abre um subprocesso (~1,3 s): ok para documentos, caro para milhares de arquivos pequenos de uma vez.
- O `onnxruntime` escreve um aviso de telemetria na partida (sem efeito: telemetria desligada no código, e o worker
  não tem saída para a internet).
- Busca exata: ver gatilho de HNSW na seção 4.

## 11. Pendências

1. Autorizar **push** do repositório `brasilgb/vetorml` e o avanço do ponteiro do submódulo na infra.
2. Emitir a credencial real do VetorLeads com permissões (ex.: `--permission knowledge:search --permission knowledge:read`)
   e conceder as bases globais quando o conteúdo real existir (`create-base` / `grant-base` / `ingest`).
3. Carregar os manuais reais e recalibrar os limiares com perguntas reais.
4. Opcional: alerta de trabalhos `failed` (consultar `cli queue-status`) e retenção de `knowledge_search_logs`.

## 12. Operação

```sh
cd /opt/infra-abrasil/gateway/vetorml; C="docker compose --env-file .env"
$C run --rm -T migrate python -m vetorml.cli create-client vetorleads-prod --application vetorleads \
   --tenant <id> --permission knowledge:read --permission knowledge:search > /caminho/seguro/token
$C run --rm -T migrate python -m vetorml.cli set-permissions <cliente> --permission knowledge:search ...
$C run --rm -T migrate python -m vetorml.cli create-base politicas --name "Políticas" --scope global
$C run --rm -T migrate python -m vetorml.cli grant-base <id> --application vetorleads [--tenant <id>]
$C run --rm -T migrate python -m vetorml.cli revoke-base <id> --application vetorleads [--tenant <id>]
$C run --rm -T -v /caminho/manual.pdf:/in/manual.pdf:ro migrate python -m vetorml.cli ingest <base> /in/manual.pdf --external-id manual
$C run --rm -T migrate python -m vetorml.cli list-bases | queue-status | reindex-all [--base-id N]
$C logs -f worker
```

## 13. Rollback

```sh
cd /opt/infra-abrasil/gateway/vetorml; C="docker compose --env-file .env"
$C stop worker api                                   # banco intacto
./scripts/backup.sh                                   # guarda o estado atual antes de voltar
$C run --rm migrate alembic downgrade 0001_foundation # remove só as tabelas de conhecimento; credenciais ficam
cp .env.bak-0.1.0 .env                                # VETORML_TAG=0.1.0, API 512m (imagem 0.1.0 preservada)
$C rm -sf worker && $C up -d --no-deps api
```

Para voltar a qualquer momento ao estado exato anterior à migração, restaurar
`backups/vetorml_pre_0002_20261130.pgdump` (abaixo). **Nunca** usar `down -v` nem remover o volume `vetorml_pgdata`.

## 14. Backup e restauração

- Backup diário pelo cron existente (`40 2 * * *`, `scripts/backup.sh`): o `pg_dump` inclui documentos originais
  (bytea), fragmentos, embeddings, fila, auditoria, RLS e a configuração de busca.
- Validação sem tocar na produção: `./scripts/restore-test.sh [arquivo.pgdump]` restaura num PostgreSQL+pgvector
  descartável (rede interna, sem volume) e confere revisão, extensão, contagens, modelo ativo e distância vetorial.
  Executado antes (`0001_foundation`) e depois (`0002_knowledge`) do deploy: ok.
- Restauração real (após `./scripts/backup.sh` do estado atual):
  `docker compose --env-file .env exec -T -u postgres db pg_restore -d vetorml --clean --if-exists < <arquivo.pgdump>`.
  Fragmentos podem ser regenerados a partir dos documentos originais com `cli reindex-all`.
