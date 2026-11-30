# VETORML-03 — Motor centralizado de classificação de intenções

Versão do código `0.3.0` · migração `0003_classification` · classificador `vetorml-intent@1.0.0`.
O motor não depende de IA generativa, usa só o `multilingual-e5-small` que já está na imagem e não executa ações.

## 1. Arquitetura

```
mensagem ──► classifiers.py ──► decision.py ──► resultado (API)        execução de ações: fora do VetorML
             regex · keywords   combinação        trace_id, principal,  (actions.py só define o contrato;
             embeddings         + decisão         secundárias, revisão   nada é registrado nem chamado)
             [supervisionado]   (limiares)
```

| Módulo (`app/vetorml/classification/`) | Papel |
|---|---|
| `text.py` | Normalização (minúsculas, sem acentos, abreviações de chat) e janela de negação |
| `catalog.py` | Catálogo efetivo com precedência **tenant > aplicação > global** por slug, filtro de canal e revisão (hash) |
| `classifiers.py` | `RegexClassifier`, `KeywordClassifier`, `EmbeddingClassifier` e o contrato `SupervisedClassifier` |
| `decision.py` | Combinação noisy-OR ponderada por método, principal/secundárias, desconhecida e motivos de revisão |
| `engine.py` | Orquestração pura (sem banco); cai para só regras se o modelo falhar (`degraded`) |
| `service.py` | Banco: catálogo visível, versão ativa, persistência do resultado |
| `actions.py` | Contrato da camada de execução, sem implementação |

- **Pontuação:** valores de 0 a 1 servem para ordenar e aplicar limiares. **Não são probabilidades.** A similaridade
  do embedding vira sinal por uma rampa linear entre `low=0.82` e `high=0.92`, usando a média dos 2 melhores exemplos.
- **Contexto:** o motor aplica só regras às 3 últimas mensagens. Esse contexto reforça intenções não conversacionais
  com peso 0,35, e só quando a mensagem atual é curta (até 6 tokens) ou já tem sinal próprio. Uma intenção sustentada
  só pelo contexto recebe o motivo `context_dependent`.
- **Prioridade:** as intenções conversacionais (`priority=0`) só viram principal quando nenhuma intenção substantiva
  passa do limiar.
- **Revisão humana:** os motivos são `unknown_intent`, `low_score` (< 0,60), `ambiguous` (categorias diferentes a
  menos de 0,10 de distância), `sensitive_intent` (`review_always`: reclamação, cancelamento, atendimento humano,
  spam e desconhecida), `context_dependent` e `degraded`.
- **Limiares versionados no banco:** ficam em `classifier_versions.config`. A API recusa com 503 uma versão ativa
  incompatível com o código.

## 2. Catálogo inicial (global, `migrations/data/0003_intent_catalog.json`)

São 16 intenções, com 143 regras (palavras-chave e regex) e 75 exemplos, todos genéricos e sem regra específica do
VetorLeads. Categorias: `conversacional`, `comercial`, `suporte`, `financeiro`, `retencao`, `ruido` e `indefinida`.
O slug `intencao_desconhecida` é reservado: não pode ser substituído e não tem regras.

As aplicações criam intenções próprias pela API: privadas do tenant (`classification:write`) ou da aplicação
(`classification:write` + `classification:manage`). Uma intenção de tenant com o mesmo slug de uma global a substitui
e pode desativá-la. Pela API só se cadastram palavras-chave; regex só pela CLI.

## 3. Banco (migração `0003_classification`)

Tabelas: `classifier_versions`, `intents`, `intent_rules`, `intent_examples`, `classification_results` e
`classification_feedback`.

- **Resultados:** guardam só o SHA-256 e o tamanho da mensagem, **nunca o texto**.
- **Feedback:** só guarda o texto quando a aplicação envia `message_text` explicitamente (opt-in).
- **RLS:** todas as tabelas de escopo têm políticas para `vetorml_api`. Intenções globais são só leitura. Regras e
  exemplos herdam a visibilidade da intenção. Resultados e feedback ficam restritos a aplicação + tenant.
- **Constraint `ck_api_clients_permissions`:** passa a aceitar `classification:classify|read|write|manage|feedback`.
  O downgrade remove essas permissões das credenciais antes de restaurar a constraint.

**Privilégios novos (só `vetorml_api`; o worker não acessa estas tabelas):**

| Objeto | Privilégio |
|---|---|
| `classifier_versions` | SELECT |
| `intents`, `intent_rules`, `intent_examples` | SELECT, INSERT |
| `intents` | UPDATE (name, category, description, priority, review_always, channels, active, updated_at) |
| `intent_rules`, `intent_examples` | UPDATE (active) |
| `classification_results`, `classification_feedback` | SELECT, INSERT |

A API não tem DELETE: a remoção é sempre lógica. A auditoria reutiliza `knowledge_audit_log`.

## 4. API (`/v1/classification`, Bearer + `X-Tenant-ID`)

| Método | Rota | Permissão |
|---|---|---|
| POST | `/classify` | `classification:classify` |
| GET | `/results/{trace_id}` | `classification:read` |
| GET | `/intents` (`?effective=true&channel=`) · `/intents/{id}` | `classification:read` |
| POST | `/intents` · PATCH `/intents/{id}` | `classification:write` (+ `manage` para escopo `application`) |
| POST | `/intents/{id}/examples` · `/intents/{id}/keywords` | idem |
| DELETE | `/intents/{id}/examples/{eid}` · `/intents/{id}/rules/{rid}` (desativa) | idem |
| POST | `/feedback` | `classification:feedback` |

Rate limit: o grupo `classify` aceita 300/min (`VETORML_RATE_CLASSIFY_PER_MIN`); escrita e feedback usam o grupo
`write`. Para desligar os embeddings no processo, use `VETORML_CLASSIFY_USE_EMBEDDINGS=false` (repassada pelo `compose.yaml` do VetorML, assim como `VETORML_RATE_CLASSIFY_PER_MIN`).

```sh
curl -s http://vetorml-api:8000/v1/classification/classify -H "Authorization: Bearer $TOKEN" -H "X-Tenant-ID: t-1" \
  -H 'Content-Type: application/json' \
  -d '{"message":"Oi! Quanto custa e tem teste grátis?","channel":"whatsapp","external_ref":"msg-123"}'
# → trace_id, primary_intent{slug,name,category,score}, secondary_intents[], category, score, method,
#   unknown, needs_review, review_reasons[], classifier_version, catalog_revision, candidates[], timings_ms
```

## 5. Aprendizado futuro (sem treinamento nesta etapa)

- A interface `SupervisedClassifier` já está no motor. O peso dela na combinação fica reservado (0,8) e entra só
  quando houver uma implementação registrada.
- `classifier_versions` tem `kind='supervised'`, `training_data_sha256` e `metrics` para versionar modelos futuros.
- Curadoria humana pela CLI: `feedback-list`, `feedback-review <id> --approve|--reject [--promote] --reviewer X`.
  O `--promote` transforma o texto aprovado em exemplo, mas só de uma intenção do próprio tenant, nunca global.
  `export-feedback` gera JSONL com o feedback aprovado.
- Nada é retreinado e nenhuma regra é alterada automaticamente.

## 6. Testes

- **Testes de código executados:** `tests/test_classification_unit.py` com **41 aprovados**, sem banco e sem modelo
  (embeddings simulados). Cobrem:
  - catálogo e regex;
  - normalização e negação;
  - 17 frases de referência por regras;
  - múltiplas intenções, desconhecida, revisão, contexto e modo degradado;
  - precedência de escopo e canal;
  - cache de vetores;
  - contrato da API, permissões contra a migração e grupos de rate limit.
- Análise estática: sintaxe e imports de todos os módulos, e coleta dos testes integrados.
- **Escritos, mas reservados para a homologação final** (`scripts/test.sh`): `tests/test_classification.py` (10
  testes de API, isolamento, RLS, permissões, precedência, feedback e resultado sem texto) e a extensão do
  `test_zz_migrations.py` (ida e volta 0003 → 0002 → 0001 → head).

## 7. Testes operacionais pendentes (homologação final)

1. `scripts/test.sh` completo: migração 0003 em PostgreSQL real, RLS e testes integrados.
2. Calibrar `low`/`high` dos embeddings e os limiares de decisão com mensagens reais anonimizadas. Os valores atuais
   são iniciais e conservadores. Ajustar criando uma nova linha em `classifier_versions`.
3. Medir a latência do `/classify`. A primeira chamada de cada processo calcula os vetores dos 75 exemplos; depois
   eles ficam em cache LRU.
4. Backup antes da migração, `alembic upgrade head` e conferência das contagens: 16 intenções e versão 1.0.0 ativa.

## 8. Deploy e rollback (quando autorizado)

Siga a mesma rotina da VETORML-02:

1. Backup.
2. `VETORML_TAG=0.3.0` no `.env`.
3. `$C build api worker`.
4. `$C run --rm migrate`.
5. `$C up -d api worker`.

Rollback:

1. `$C run --rm migrate alembic downgrade 0002_knowledge`.
2. Volte `VETORML_TAG=0.2.0`.
3. `$C up -d api worker`.

Nenhum serviço novo, nenhuma porta nova e nenhuma mudança no Compose global ou no Nginx.
