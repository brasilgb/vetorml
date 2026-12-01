# Contrato de sincronização de conhecimento (VETORML-11)

Contrato para qualquer aplicação da ABrasilSistemas (VetorLeads hoje; VetorOS, VetorSales, VetorSmart, VetorFlex,
VetorChat depois) publicar no VetorML o conhecimento que mantém no próprio banco. A aplicação continua sendo a
**fonte oficial**; o VetorML guarda a **representação versionada** (JSON original + fragmentos + embeddings).

## Regras

1. **Sem acesso ao PostgreSQL.** Toda escrita passa pela API interna `http://vetorml-api:8000/v1/knowledge`.
2. **Outbox transacional na aplicação.** A alteração do conteúdo e o evento são gravados na mesma transação.
   Um job de fila envia o evento; um agendamento retoma os vencidos. A indisponibilidade do VetorML nunca bloqueia
   a publicação local.
3. **Versão de origem monotônica.** Cada evento leva `source_version` (o id do evento na outbox serve). O VetorML
   recusa com `409 {"code": "stale_source_version"}` um envio ou uma exclusão com versão **menor** que a já aplicada
   ao mesmo `external_id`, inclusive depois de excluído. Mesma versão com conteúdo diferente também é recusada.
   O consumidor trata o 409 como "superado", sem retentativa.
4. **Idempotência e deduplicação.** Conteúdo com o mesmo SHA-256 da última versão devolve `200 deduplicated=true`
   e só avança `source_version`. Nada é reprocessado nem há embeddings novos.
5. **Um documento por tópico.** Só o tópico alterado gera versão nova e novos embeddings. A versão anterior continua
   na busca até a nova ficar `ready` (troca atômica no worker).
6. **Só conteúdo publicado.** Rascunhos, credenciais e dados privados não saem da aplicação. A despublicação vira
   exclusão.
7. **Logs sem conteúdo.** Registre chave, operação, id do evento e status HTTP.

## Credencial e bases

| Item | Valor |
|---|---|
| Credencial de sincronização | uma por aplicação: `knowledge:manage`, `knowledge:write`, `knowledge:read`; tenant técnico (ex.: `platform`) |
| Conhecimento global do produto | base `scope=application` da aplicação (ex.: `vetorleads-manual`, id 4 em produção) |
| Conhecimento privado de tenant | base `scope=tenant` (dona: aplicação + tenant); nunca visível a outro tenant ou aplicação |
| Leitura pela aplicação | só com concessão explícita (`grant-base <id> --application <app> [--tenant <t>]`) |

## Identificação

- `external_id`: `<tipo>:<documento>:<tópico>`, ex.: `manual:vetorleads-manual:primeiros-passos`.
- `source`: o documento (ex.: `vetorleads-manual`); `source_uri`: caminho público do tópico (ex.: `/ajuda/<slug>`).
- `metadata`: `application`, `document`, `topic`, `module`, `language`, `visibility`, `payload_hash`.
- Arquivo enviado (`format=json`), schema `vetor-knowledge-topic/1`:

```json
{"schema": "vetor-knowledge-topic/1", "application": "vetorleads", "document": "vetorleads-manual",
 "topic": "primeiros-passos", "module": "Início", "language": "pt-BR", "visibility": "product",
 "title": "Primeiros passos", "keywords": ["painel"], "position": 1, "content": "Intro.\n\n## Objetivo\n..."}
```

O `content` pode ser Markdown: os títulos internos viram subseções dos fragmentos.

## Endpoints usados

| Operação | Chamada |
|---|---|
| Publicar/atualizar | `POST /v1/knowledge/documents` (multipart: `file`, `knowledge_base_id`, `external_id`, `source_version`, `format`, `title`, `source`, `source_uri`, `metadata`) → 202 novo, 200 deduplicado, 409 superado |
| Excluir | `DELETE /v1/knowledge/documents/{id}?source_version=N` → 200, 404 (já não existe), 409 superado |
| Reconciliar | `GET /v1/knowledge/documents?knowledge_base_id=&external_id_prefix=&include_deleted=&after_id=&limit=` (sem conteúdo: id, external_id, status, checksum, source_version, versões) |
| Acompanhar | `GET /v1/knowledge/documents/{id}`, `GET /v1/knowledge/jobs/{id}` |

Cabeçalhos: `Authorization: Bearer <token>` e `X-Tenant-ID: <tenant técnico>`.

## Retentativas no consumidor

- Conexão recusada/timeout, 429 e 5xx: nova tentativa com backoff exponencial (30 s → 1 h; respeita `Retry-After`),
  até um limite configurável; depois `failed`.
- 401, 403, 404 (no envio) e 422: `failed` sem retentativa automática (erro de configuração ou contrato).
- Comando de reconciliação: reenvia tudo (deduplicado pelo hash) e exclui documentos remotos sem origem publicada.

Implementação de referência: VetorLeads `App\Services\VetorMl\KnowledgeSync` e `php artisan vetorml:knowledge-sync`.
