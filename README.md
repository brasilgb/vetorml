# VetorML

Serviço interno de inteligência compartilhada da ABrasilSistemas (FastAPI + PostgreSQL/pgvector).
Primeiro consumidor: VetorLeads. Sem porta publicada e sem rota no proxy: só é alcançável pela rede
`infra-abrasil-network`, em `http://vetorml-api:8000`.

Relatório da fundação, topologia, operação e reversão: [`docs/VETORML-01.md`](docs/VETORML-01.md).
Contrato: [`docs/openapi.json`](docs/openapi.json).

```sh
cd /opt/infra-abrasil/gateway/vetorml
./scripts/test.sh                                   # suíte em PostgreSQL+pgvector descartável
docker compose --env-file .env ps                   # estado
docker compose --env-file .env run --rm migrate     # alembic upgrade head
docker compose --env-file .env run --rm -T migrate python -m vetorml.cli list-clients
```
