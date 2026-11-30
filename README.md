# VetorML

Serviço interno de inteligência compartilhada da ABrasilSistemas (FastAPI + PostgreSQL/pgvector).
Primeiro consumidor: VetorLeads. Sem porta publicada e sem rota no proxy: só é alcançável pela rede
`infra-abrasil-network`, em `http://vetorml-api:8000`.

- Fundação (topologia, credenciais, operação, reversão): [`docs/VETORML-01.md`](docs/VETORML-01.md).
- Base de conhecimento e busca semântica (ingestão, embeddings, busca híbrida, segurança): [`docs/VETORML-02.md`](docs/VETORML-02.md).
- Classificação de intenções (regras + palavras-chave + embeddings, catálogo por escopo, feedback): [`docs/VETORML-03.md`](docs/VETORML-03.md).
- Motor de decisões (políticas, templates, evidências, sugestões e composição simulada): [`docs/VETORML-04.md`](docs/VETORML-04.md).
- Contrato: [`docs/openapi.json`](docs/openapi.json).

Serviços (projeto Compose `vetorml`): `db` (PostgreSQL 17 + pgvector 0.8.0), `api` (FastAPI), `worker` (fila de
ingestão no próprio PostgreSQL) e `migrate` (perfil `tools`: Alembic + CLI de administração).

```sh
cd /opt/infra-abrasil/gateway/vetorml
C="docker compose --env-file .env"
./scripts/test.sh                                   # suíte em PostgreSQL+pgvector descartável (com o modelo real)
$C ps                                               # estado
$C run --rm migrate                                 # alembic upgrade head
$C run --rm -T migrate python -m vetorml.cli list-clients
$C run --rm -T migrate python -m vetorml.cli list-bases
$C run --rm -T migrate python -m vetorml.cli queue-status
$C run --rm -T migrate python -m vetorml.cli list-intents
$C run --rm -T migrate python -m vetorml.cli feedback-list
./scripts/backup.sh && ./scripts/restore-test.sh    # backup + restauração em banco descartável
```

Modelo de embeddings: `intfloat/multilingual-e5-small` (MIT), ONNX int8, revisão `614241f6`, 384 dimensões,
embutido na imagem e verificado por SHA-256. Avaliação e justificativa em `docs/VETORML-02.md`;
avaliação reproduzível em `eval/` (corpus e perguntas fictícios).

## Homologação e integração

- [VETORML-05](docs/VETORML-05.md) registra o escopo homologado, os resultados e as pendências.
- [VETORML-06](docs/VETORML-06.md) registra a avaliação do classificador supervisionado, a curadoria e a carga.
- [Treinamento, ativação e rollback](docs/supervised-intents.md) descreve o pipeline offline e os critérios de revisão.
- [Contrato VetorLeads](docs/integrations/vetorleads.md) cobre autenticação, idempotência, feedback e avaliação em shadow mode.
- `/health` verifica o processo e `/ready` verifica a conexão e o pgvector, com a revisão do schema.
- Os logs JSON de acesso usam o campo `route` para o padrão da rota e `request_id` para correlação. Agregue erros pelo status HTTP. Conte decisões persistidas pelo evento `decision_completed` e derive as taxas a partir de `classification_fallback` e `needs_review`. Latência por etapa está em `timings_ms` e consumo generativo em `provider_usage`. O `trace_id` serve para investigação no log e deve ficar fora das dimensões de agregação. Use as métricas já disponíveis no host Docker para CPU e memória de cada serviço.
