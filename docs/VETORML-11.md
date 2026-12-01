# VETORML-11 — Complemento: sincronização centralizada dos manuais

01/12/2026. Implementado e testado. **Sem deploy**: a produção continua com VetorML `0.10.0-e5f7d88` (revisão 0006) e VetorLeads `main-0821e18`. O piloto Shadow não foi alterado.

Commits locais, sem push: VetorML `53bce2e` e VetorLeads `afb675b`.

## 1. Auditoria

**VetorLeads (MySQL, fonte oficial)**

- O manual fica em `docs/manual/vetorleads-manual.json` (23 tópicos, Markdown no campo `content`).
- O RootAdmin importa o arquivo por `HelpManualImporter`. O arquivo é validado por inteiro. Depois disso, `help_topics` recebe create ou update, só quando algo mudou. O histórico fica em `help_manual_imports`.
- Não existe tela de edição nem de exclusão. Tópicos ausentes do arquivo são mantidos. A remoção é feita por `published=false` ou por exclusão direta do modelo.
- O conteúdo é global do produto (não pertence a um tenant). A Central de Ajuda lê só os publicados.

**VetorML (PostgreSQL)**

- A base `knowledge_bases` tem três escopos: `global`, `application` e `tenant`. A leitura de bases de aplicação e globais exige concessão explícita (`knowledge_base_grants`). O RLS funciona como segunda barreira.
- `knowledge_documents` tem `external_id` único entre os ativos. `knowledge_document_versions` guarda os bytes originais e o SHA-256. `knowledge_chunks` guarda os fragmentos e os embeddings e5-small.
- A fila `knowledge_ingestion_jobs` é processada pelo worker.
- O que já existia:
  - deduplicação por hash;
  - troca atômica de versão, em que a anterior continua servindo até a nova ficar `ready`;
  - exclusão lógica imediata com purge assíncrono;
  - busca híbrida restrita a `current_version`.
- Em produção, a base 4 `vetorleads-manual` (`scope=application`) tem um único documento legado, o id 9. Ele contém o manual inteiro em um só JSON, com 139 fragmentos. A base está concedida apenas ao tenant de homologação `vetorml08-test`.

**Lacunas encontradas**

- Não havia proteção contra eventos fora de ordem: a numeração das versões é interna.
- Não havia listagem para reconciliação.
- O Markdown dentro do JSON virava um bloco só, sem seções.
- Não existia sincronização a partir do VetorLeads.

## 2. Implementação (reaproveitando as estruturas existentes)

### VetorML

- **Migração `0007_knowledge_source_version`.** Adiciona a coluna `knowledge_documents.source_version`, um índice que inclui os documentos excluídos e `GRANT UPDATE (source_version)` para `vetorml_api`.
- **`POST /v1/knowledge/documents` aceita `source_version`, que exige `external_id`.**
  - Versão menor que a já aplicada, mesmo após uma exclusão: `409 stale_source_version`.
  - Mesma versão com outro conteúdo: 409.
  - Mesmo hash: `200 deduplicated`. Apenas a versão avança, sem reprocessamento.
- **`DELETE /v1/knowledge/documents/{id}?source_version=N`.** Trava a linha e recusa com 409 uma exclusão mais antiga.
- **`GET /v1/knowledge/documents` (nova).** Lista uma base visível, paginada e sem conteúdo, com `external_id`, `checksum`, `source_version` e o estado. Outra aplicação recebe 404.
- **Extração.** No JSON, um `content` em Markdown agora gera subseções (`título do tópico › seção`).
- **Contrato reutilizável** para as demais aplicações: [`docs/integrations/knowledge-sync.md`](integrations/knowledge-sync.md). O OpenAPI foi regenerado.

### VetorLeads

- **Tabelas novas.** `vetorml_knowledge_outbox` guarda o evento persistente, com o payload JSON original e o hash. `vetorml_knowledge_documents` guarda o estado por documento: id remoto, versão ativa, hash, status, falhas, último erro e última sincronização.
- **Gravação do evento.** O `HelpTopic::saved/deleted` grava o evento **na mesma transação** da alteração e despacha `PublishVetorMlKnowledge` com `afterCommit`. A importação, a edição, a exclusão e a troca de slug são cobertas.
- **O que é enviado.**
  - Só tópicos publicados.
  - Rascunho novo ou editado não gera evento.
  - Despublicar ou excluir gera exclusão.
  - Tópico sem mudança não gera evento, então a reimportação idêntica não gera nada.
- **Envio (`KnowledgeSync::publishDue`)**, com lock único:
  - Por documento, só o evento mais recente é enviado. Os anteriores viram `superseded`, o que resolve concorrência e ordem.
  - `source_version` é o id do evento.
  - Falha de conexão, 429 e 5xx: backoff de 30 s a 1 h, até 12 tentativas.
  - 401, 403 e 422: `failed`, com `--retry-failed` para reenviar.
  - 409: superado.
  - Os logs registram só a chave, a operação, o evento e o status HTTP.
- **Identificação.**
  - `external_id` no formato `manual:vetorleads-manual:<slug>`.
  - `source=vetorleads-manual` e `source_uri=/ajuda/<slug>`.
  - `metadata` com `application`, `document`, `topic`, `module` (a categoria), `language` (pt-BR), `visibility` (product) e `payload_hash`.
  - O arquivo segue o schema `vetor-knowledge-topic/1`.
- **`php artisan vetorml:knowledge-sync`:**
  - sem opções, mostra o status;
  - `--publish` roda a cada minuto no scheduler, quando está ligado, e limpa eventos resolvidos com mais de 30 dias;
  - `--full` faz a sincronização integral, deduplicada pelo hash;
  - `--reconcile` exclui do VetorML os documentos sem tópico publicado e aceita `--dry-run`;
  - `--retry-failed` devolve os eventos com falha à fila.
- **Configuração.** Fica desligado por padrão: `VETORML_KNOWLEDGE_SYNC_ENABLED`, `VETORML_KNOWLEDGE_URL` (padrão: a URL do Shadow), `VETORML_KNOWLEDGE_TOKEN_FILE`, `VETORML_KNOWLEDGE_TENANT` (`platform`) e `VETORML_KNOWLEDGE_BASE_ID`.

### Decisões

- **Um documento no VetorML por tópico.** Só o tópico alterado gera versão nova e embeddings novos (requisito 9). A versão anterior continua ativa até a nova ficar pronta, por documento (requisito 10). Não existe troca atômica do manual inteiro.
- **Escopo do manual.** O manual é conhecimento global do produto e fica na base de aplicação. Conhecimento privado de tenant vai em bases `scope=tenant`, que já existiam e são isoladas (requisito 12).
- **Credencial própria.** O token fica em arquivo, separado da credencial do piloto. A credencial do piloto não tem `knowledge:*`, por isso a busca não interfere no Shadow (requisito 20).

## 3. Testes

| Suíte | Infra | Resultado |
|---|---|---|
| VetorML completa (`scripts/test.sh`) | PostgreSQL+pgvector real e descartável, worker e modelo reais | **178 passed** (3 novos de sincronização e 1 de extração; migração 0007 com ida e volta) |
| VetorLeads completa (`vetorleads-test:php-gd`, SQLite) | VetorML simulado por `Http::fake` | **1816 passed**, 1 skipped (o de integração, que roda pelo script) |
| Pint e PHPStan (VetorLeads) | — | sem erros |
| **Integração real** (`scripts/knowledge-sync-it.sh`) | VetorLeads → VetorML descartável (API, worker, pgvector e modelo), rede interna | **1 passed (17 asserções)** |

A integração real cobriu:

1. **Publicação do manual real.** Os 23 tópicos foram sincronizados e indexados, e a busca pelo título devolve o tópico certo.
2. **Reimportação idêntica e `--full`.** Nenhum evento novo e nenhuma versão nova.
3. **Edição de um tópico.** Só aquele documento ganhou versão. A busca pela frase nova devolve o trecho novo.
4. **Despublicação.** O tópico saiu da busca ativa.
5. **VetorML inacessível.** A publicação local foi concluída e o evento ficou `pending`. Depois, `--publish` sincronizou.
6. **Isolamento.** A busca do VetorLeads não traz a base do VetorSales, e a do VetorSales não traz o manual.

Conferido no banco ao final: 23 documentos ativos, 0 fragmentos fora da versão atual, 0 `external_id` duplicados, 0 trabalhos com falha e 0 ocorrências do token nos logs.

Cenários testados só com simulação (`Http::fake`): eventos concorrentes e fora de ordem, 409 sem sobrescrita, erro 401 sem laço de retentativa e reconciliação que remove o documento legado.

## 4. Deploy (não executado; requer autorização)

1. **VetorML:**
   - Fazer o backup com `scripts/backup.sh`.
   - Gerar a imagem com `docker build -t vetorml-api:0.11.0-53bce2e .` e definir `VETORML_TAG` no `.env`, guardando o backup em `.env.bak-0.10.0-pre-0.11.0`.
   - Rodar `docker compose --env-file .env --profile tools run --rm migrate`, que leva a revisão de 0006 para 0007.
   - Rodar `up -d --no-deps api worker`.
2. **Credencial:**
   - Executar `migrate … python -m vetorml.cli create-client vetorleads-manual-sync --application vetorleads --tenant platform --permission knowledge:manage --permission knowledge:write --permission knowledge:read`.
   - Gravar o token em `secrets/vetorleads-manual-sync.token` (0600) e instalá-lo como arquivo 0440 root:33, montado só leitura no VetorLeads.
3. **VetorLeads:**
   - Gerar a imagem `main-afb675b` para `vetorleads`, `-worker` e `-scheduler` (retag do override antes).
   - Fazer o dump e rodar `migrate`.
   - Incluir no override `VETORML_KNOWLEDGE_SYNC_ENABLED=true`, `VETORML_KNOWLEDGE_BASE_ID=4`, `VETORML_KNOWLEDGE_TOKEN_FILE=…`.
   - Rodar `up -d --no-deps` nos três serviços.
4. **Carga inicial:**
   - Rodar `php artisan vetorml:knowledge-sync --reconcile --dry-run`, que deve listar só o documento legado 9.
   - Em seguida, rodar `--full --reconcile`: envia os 23 tópicos e exclui o legado.
   - Conferir com `vetorml:knowledge-sync`.
5. **Concessões:** não incluir nenhuma concessão nova. A base 4 continua concedida só ao `vetorml08-test`. Liberar a leitura ao tenant 1 é uma decisão à parte, que pode afetar o piloto.

**Reversão:**

- VetorLeads: desligar `VETORML_KNOWLEDGE_SYNC_ENABLED`. A publicação local não depende do VetorML. Se for o caso, rodar `migrate:rollback --step=1` e voltar a imagem `main-0821e18`.
- VetorML: imagem `0.10.0-e5f7d88` e `alembic downgrade 0006_message_correlation`, que remove só a coluna nova.
- Os documentos por tópico podem ser excluídos com `DELETE`. Para restaurar o legado, reenviar o JSON pela CLI `ingest 4`.

## 5. Pendências

- O push e o deploy dependem de autorização.
- As demais aplicações podem aderir seguindo o contrato `knowledge-sync.md`.
- A concessão de leitura da base 4 aos tenants reais depende de decisão do responsável, fora do piloto.
