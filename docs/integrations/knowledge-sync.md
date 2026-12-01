# Contrato de sincronização de conhecimento (VETORML-11, atualizado na VETORML-13)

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
- **409 `stale_source_version` no evento mais recente do documento (VETORML-12):** a fonte oficial foi restaurada de
  backup e os ids da outbox recomeçaram abaixo da versão já aplicada. Se não existe evento local mais novo para o
  documento, reenviar **uma vez** com `source_version = <source_version da resposta> + 1` e guardar a versão aplicada;
  os envios seguintes usam `max(id do evento, última aplicada + 1)`. Se existe evento mais novo, o 409 é superação normal.

Implementação de referência: VetorLeads `App\Services\VetorMl\KnowledgeSync` e `php artisan vetorml:knowledge-sync`.

## Assistente de conhecimento: leitura (VETORML-12)

- **Credenciais separadas.** A sincronização usa `knowledge:manage + knowledge:write + knowledge:read` e não busca.
  O assistente usa uma credencial só com `knowledge:search`, no mesmo tenant técnico (`platform`).
- **Concessão no VetorML.** Uma única concessão da base do manual para `<aplicação>/platform`
  (`cli grant-base <id> --application <app> --tenant platform`). Ela não dá acesso a bases de outras aplicações nem
  a bases privadas de tenants: as duas devolvem 404, e o RLS é a segunda barreira.
- **Concessão por tenant na aplicação.** O manual é conteúdo do produto, igual para todos. Quem pode usar o assistente
  é decidido pela aplicação (tenant ativo, membro ativo), com registro idempotente e auditável e reconciliação com
  `--dry-run`. O VetorML não precisa conhecer cada tenant para isso.
- **Regra de resposta (extrativa).** `POST /v1/knowledge/search` com `knowledge_base_ids=[base do manual]`, `top_k=5`
  e `mode=hybrid`. Vale o primeiro resultado com `evidence=true` cujo `external_id` é um tópico **publicado
  localmente**. Nenhum resultado assim = abstenção. Os passos e o texto vêm do tópico local. A rota interna só é
  oferecida se existir e se o usuário passar nos middlewares dela.
- **Falha do VetorML** (timeout, 401, 5xx): o assistente fica indisponível e a busca local da Central continua.
  Nenhuma outra operação depende dele.
- **Privacidade.** A aplicação guarda só o hash e o tamanho da pergunta, o tópico, o resultado, a latência e a
  avaliação útil/não útil. O VetorML já registra só o hash da consulta.

Implementação de referência: VetorLeads `App\Services\HelpAssistant\KnowledgeAssistant`, `TopicLinks`,
`App\Services\VetorMl\KnowledgeAccess` e `php artisan vetorml:knowledge-grants [--dry-run]`.
Avaliação: `scripts/assistant-eval.sh` com `eval/vetorleads-assistant-v1.json`.

## Adesão das aplicações (VETORML-13, 01/12/2026)

| Aplicação | Manual | Base no VetorML | Situação |
|---|---|---|---|
| VetorLeads | `docs/manual/vetorleads-manual.json` (Markdown, 31 tópicos na revisão 1.5) | `vetorleads-manual` (id 4) | Em produção: sincronização e assistente |
| VetorOS | `public/documentation/doc-vetoros.json` (HTML, 34 tópicos) | `vetoros-manual` (a criar no deploy) | Implementado, **desligado por flag** |
| VetorSales | `public/documentation/manual-vetorsales.json` (blocos, 17 seções) | `vetorsales-manual` (a criar no deploy) | Implementado, **desligado por flag** |
| VetorSmart, VetorFlex, ABrasilSistemas | Sem manual nem Central de Ajuda | — | Não aderir até haver documentação |
| VetorChat | Sem repositório próprio nesta VPS | — | Não aderir |

**Regras da adesão (VetorOS e VetorSales):**

- **Exclusão modelo a modelo.** O importador remove os tópicos ausentes do JSON um a um, na mesma transação, e cada remoção
  grava o evento de exclusão na outbox. `whereNotIn()->delete()` em massa não dispara eventos de modelo e não deve voltar.
- **Idempotência local.** Um tópico salvo sem mudança real (ex.: o MySQL reordena as chaves de uma coluna JSON) não gera
  evento: o hash do payload é comparado com o último evento do documento ou com o hash já sincronizado.
- **Formato.** O conteúdo vai em Markdown (`vetor-knowledge-topic/1`): o HTML do VetorOS e os blocos do VetorSales são
  convertidos por `App\Services\VetorMl\ManualTopicPayload`. `eval/assistant_eval.py` usa a mesma conversão (verificada
  tópico a tópico).
- **Reaproveitamento sem pacote.** `KnowledgeSync`, `KnowledgeAssistant`, o comando, o job, os modelos, a migração e o
  componente `help-assistant.tsx` são **idênticos** nas duas aplicações; o que muda fica em `config/services.php`
  (`application`, `document`) e em `ManualTopicPayload`. Cada aplicação builda a própria imagem a partir do próprio
  diretório, então um pacote Composer compartilhado exigiria um repositório de pacotes; fica para quando houver uma
  quarta adesão.
- **Comando.** `php artisan vetorml:knowledge-sync [--publish|--full|--reconcile|--retry-failed] [--dry-run]`.
  `--full --dry-run` mostra quantos tópicos seriam enviados e quais documentos sincronizados seriam excluídos, sem gravar.
  `--full` também recupera um restore de backup (reenvia tudo; o VetorML deduplica por hash).
- **Assistente.** `GET /app/ajuda/assistente/status`, `POST /app/ajuda/assistente`, `POST /app/ajuda/assistente/avaliacao`,
  no grupo `app` (login, acesso do tenant e assinatura ativa). Flags `VETORML_ASSISTANT_ENABLED` e, para liberação gradual,
  `VETORML_ASSISTANT_TENANTS`. A resposta vem da seção do tópico local onde a evidência foi encontrada.

## Compreensão da consulta (VETORML-13)

Desligada por padrão (`VETORML_SEARCH_QUERY_EXPANSION=false`); quando ligada, vale para todas as aplicações:

- normalização do português informal ("vc", "pq", "zap", "msg", "p/", "OS" → ordem de serviço);
- correção ortográfica **só para palavras que existem nas bases consultadas** (distância de edição 1, ou 2 a partir de
  7 letras), sem dicionário externo;
- sinônimos por aplicação (`vetorml.knowledge.query.SYNONYMS`): um grupo conta como um termo na cobertura lexical;
- peso do título e das palavras-chave do documento (`metadata.keywords`), com IDF e normalização pelo tamanho do título
  (`VETORML_SEARCH_TITLE_WEIGHT`).

As aplicações enviam `keywords` em `metadata` (VETORML-13); o VetorML atualiza os metadados mesmo quando o conteúdo é
deduplicado.

## Indicadores centralizados (VETORML-13)

`python -m vetorml.cli knowledge-stats [--application X] [--days 30] [--json]`: bases, concessões, tópicos ativos,
excluídos e não indexados, última sincronização, versões aplicadas, maior `source_version`, trabalhos pendentes e com
falha, buscas, respostas, abstenções e latência p50/p95. Nada de pergunta ou conteúdo. As avaliações útil/não útil ficam
em cada aplicação (`help_assistant_answers`).
