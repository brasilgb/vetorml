# VETORML-01 — Fundação do VetorML na VPS

Data: 30/11/2026. **Resultado: entregue e em execução privada na VPS.** Sem push (exige autorização separada).

## 1. Caminho e estado inicial

- Checkout real da infra: `/opt/infra-abrasil` (branch `main`, `a4d45c3`). Projeto criado em
  **`/opt/infra-abrasil/gateway/vetorml/`** — o diretório não existia.
- O VetorML é um **repositório Git próprio** (`git init` local, branch `main`, sem remoto), no mesmo padrão do
  `gateway/vetorflex` (clone não versionado pela infra). Não foi adicionado como submódulo: não há remoto ainda.
- O `docker-compose.yml` global, o `docker-compose.override.yml`, o Nginx e o `.env` da infra **não foram
  alterados**. As alterações locais pendentes da infra (`.env.example`, compose, nginx, submódulos) foram preservadas.
- Capacidade: 4 vCPU, 15 GiB RAM (≈10 GiB disponíveis), swap 4 GiB, disco `/` com 142 GB livres.

## 2. Topologia e decisão sobre PostgreSQL

- **Não havia PostgreSQL na VPS** (só MySQL 8.4, Redis, n8n, WAHA e os apps). Portanto foi criado um container
  **dedicado** `pgvector/pgvector:0.8.0-pg17` (fixado por digest `sha256:40b40496…`), com volume nomeado
  persistente **`vetorml_pgdata`** e sem acesso fora da rede interna.
- Projeto Compose separado **`vetorml`** (`gateway/vetorml/compose.yaml`):

```
 infra-abrasil-network (existente)          vetorml_internal (internal: true, sem saída)
 ┌───────────────────────────────┐         ┌──────────────────────────────────────┐
 │ vetorleads, nginx, ...        │         │                                      │
 │        │ http://vetorml-api:8000 ──────▶ vetorml-api-1 (uid 10001, read-only) ──▶ vetorml-db-1
 └───────────────────────────────┘         │   FastAPI/uvicorn          PostgreSQL 17 + pgvector 0.8.0
                                           └──────────────────────────────────────┘
 Nenhuma porta publicada no host. Nenhuma rota no Nginx global.
```

- Banco exclusivo **`vetorml`**, extensão `vector 0.8.0`, schema `vetorml`.
- Credenciais separadas (criadas por `db-init/10-vetorml.sh`, só na criação do volume):
  - `vetorml_migrator`: dona do banco e do schema; usada pelo Alembic e pela CLI de administração.
  - `vetorml_api`: só `CONNECT`, `USAGE` no schema e `SELECT` nas 4 tabelas atuais (concedido na migração).
    Comprovado por teste: `INSERT` e `CREATE TABLE` falham com *permission denied*. `CONNECTION LIMIT 40`.
  - `postgres`: superusuário, só para manutenção/backup via `docker compose exec -u postgres db …` (peer).
- **Segredos:** arquivos em `gateway/vetorml/secrets/` (fora do Git, diretório 0700, arquivos 0400/0440 com dono
  uid 999/10001), montados como *Compose secrets* em `/run/secrets/*`. Não passam por variável de ambiente
  (não aparecem em `docker inspect`). O `.env` do projeto (0600, fora do Git) só tem tag e limites.
  Gerados por `scripts/generate-secrets.sh`, que não sobrescreve arquivos existentes.
- Backup: `scripts/backup.sh` grava `backups/daily/<AAAAMMDD>/vetorml.pgdump` (+ `SHA256SUMS-vetorml`), no mesmo
  diretório e retenção do `backup-mysql.sh`; o dump só é aceito se `pg_restore --list` conseguir lê-lo.
  Executado com sucesso hoje (`20261130/vetorml.pgdump`, 10 KB). **Pendente:** incluir no crontab do host.

## 3. Versões

| Componente | Versão |
|---|---|
| Python (imagem) | `python:3.12-slim-bookworm@sha256:44cf1793…` |
| PostgreSQL / pgvector | 17 / 0.8.0 (`pgvector/pgvector:0.8.0-pg17@sha256:40b40496…`) |
| FastAPI / Starlette | 0.165.0 / 1.10.0 |
| Pydantic / pydantic-settings | 2.14.4 / 2.16.3 |
| SQLAlchemy / Alembic | 2.1.9 / 1.20.1 |
| psycopg (binary) | 3.3.9 |
| uvicorn | 0.55.0 |
| pytest / httpx (só imagem de teste) | 9.2.0 / 0.29.0 |

Build reproduzível: `requirements.txt` e `requirements-dev.txt` gerados por `pip-compile` (pip-tools 7.4.1) a partir
dos `.in`, com `--generate-hashes`; o Dockerfile instala com `--require-hashes` e fixa a base por digest.
Para atualizar: `docker run --rm -v "$PWD":/w -w /w python:3.12-slim-bookworm sh -c 'pip install pip-tools==7.4.1 &&
pip-compile --generate-hashes --strip-extras -o requirements.txt requirements.in'`.

## 4. API entregue

- `GET /health` → `200 {"status":"ok"}`; não toca no banco (usado no healthcheck do container).
- `GET /ready` → conecta com `vetorml_api`, executa `'[1,2,3]'::vector <-> '[1,2,4]'::vector` (= 1) e lê a revisão
  do Alembic. `200 {"status":"ready","schema_revision":"0001_foundation"}` ou `503 {"status":"unavailable"}`
  (o motivo vai só para o log, como tipo de exceção).
- `GET /v1/applications/{application}/tenants/{tenant_id}/scope` (Bearer) → verificação mínima de escopo.
  `401` + `WWW-Authenticate: Bearer` para credencial ausente/inválida/desativada; `403` para aplicação ou tenant
  fora da concessão; `422` para formato inválido. Rotas futuras reutilizam a dependência `require_scope`.
- Contrato OpenAPI: `docs/openapi.json` (Swagger/ReDoc desativados).
- Modelo de credenciais (migração `0001_foundation`): `applications`, `api_clients` (guarda só o SHA-256 do token
  `vml_…` de 256 bits, com flag `active`) e `client_tenant_grants`. Cada credencial pertence a **uma** aplicação e
  lista explicitamente seus tenants; o escopo pedido na rota é sempre validado contra essa concessão no servidor.
- Operação: usuário sem privilégios (uid 10001), rootfs somente leitura, `cap_drop: ALL`, `no-new-privileges`,
  healthcheck, limites `cpus`/`mem_limit` configuráveis no `.env` (API 1 CPU/512 MiB; banco 1 CPU/1 GiB),
  `connect_timeout` 3 s, `statement_timeout` 5 s, pool 5+5 com timeout 5 s, `--limit-concurrency 32`
  (acima disso, 503), logs JSON com `request_id` (aceita `X-Request-ID` válido ou gera um, e devolve no cabeçalho).
  O cabeçalho `Authorization` nunca é registrado.
- Fora do escopo desta etapa (como pedido): classificadores, ingestão de manuais, embeddings, integração com o
  fluxo do VetorLeads. A aplicação `vetorleads` já está cadastrada, **sem credencial emitida**.

## 5. Comandos executados (resumo)

```sh
docker pull pgvector/pgvector:0.8.0-pg17 python:3.12-slim-bookworm
pip-compile --generate-hashes ...                       # em container python:3.12
./scripts/test.sh                                       # 19 passed
./scripts/generate-secrets.sh && cp .env.example .env
docker compose --env-file .env config -q                # ok
docker compose --env-file .env build api                # vetorml-api:0.1.0
docker compose --env-file .env up -d --no-deps db
docker compose --env-file .env run --rm migrate         # Running upgrade -> 0001_foundation
docker compose --env-file .env run --rm migrate alembic current   # 0001_foundation (head)
docker compose --env-file .env up -d --no-deps api      # healthy
./scripts/backup.sh
```

## 6. Testes e resultados

| # | Teste | Infra | Resultado |
|---|---|---|---|
| 1 | `docker compose config -q` | real | ok |
| 2 | Suíte pytest (19 testes: health, ready, contrato OpenAPI, request id, 200/401/403/422, credencial desativada, API sem escrita/DDL) | **real isolada**: PostgreSQL+pgvector descartável em rede `--internal`, sem volume | 19 passed |
| 3 | Queda simulada dentro da suíte (engine apontado para porta sem banco) | simulada | `/health` 200, `/ready` 503 → 200 |
| 4 | `alembic upgrade head` / `alembic current` | real (produção VetorML) | `0001_foundation (head)` |
| 5 | Extensão + distância com `vetorml_api` via psql | real | `vector 0.8.0`, distância `1`, `current_user=vetorml_api` |
| 6 | `/health` e `/ready` a partir da `infra-abrasil-network` | real | 200 / 200 (`schema_revision: 0001_foundation`) |
| 7 | Queda do banco: containers db+api próprios em rede isolada, `docker stop`/`start` do banco | **real isolada** (fora da produção) | antes 200/200; banco fora `/health` 200, `/ready` 503; banco volta 200/200 |
| 8 | Isolamento com 2 credenciais de teste (`smoke-a` → vetorleads/smoke-1; `smoke-b` → smoke-other/smoke-2) | real (produção VetorML) | próprio escopo 200 (2×); outro tenant 403; outra aplicação 403; escopo alheio 403; sem credencial 401; token inválido 401 |
| 9 | Correlação: `X-Request-ID: vetorml01-smoke` aparece no log de acesso | real | ok |
| 10 | Busca por tokens `vml_…`/`password` nos logs da API | real | 0 ocorrências |
| 11 | Backup + `pg_restore --list` | real | ok |

As credenciais de teste e a aplicação `smoke-other` foram **removidas** depois do teste 8 (`api_clients` = 0).

## 7. Portas, consumo e demais containers

- `vetorml-api-1` e `vetorml-db-1`: `PortBindings` vazios; nada escuta em 5432/8000 no host; nenhuma ocorrência de
  `vetorml` no Nginx. A rede `vetorml_internal` é `internal=true`; o banco está só nela.
- `docker stats --no-stream`: `vetorml-api-1` 0,19% CPU, 64 MiB / 512 MiB; `vetorml-db-1` 6,7% CPU (logo após
  partida), 35 MiB / 1 GiB.
- Demais 28 containers saudáveis. O `vetorflex-worker-1` aparecia em `health: starting` porque reinicia a cada hora
  por desenho (`queue:work --max-time=3600`, exit 0); não tem relação com o VetorML.
- Nenhum serviço compartilhado foi reiniciado; o PostgreSQL é novo e exclusivo; o proxy global não foi tocado.

## 8. Operação

```sh
cd /opt/infra-abrasil/gateway/vetorml
C="docker compose --env-file .env"
$C ps; $C logs -f api
$C run --rm -T migrate python -m vetorml.cli add-application <slug> --name "<Nome>"
$C run --rm -T migrate python -m vetorml.cli create-client <nome> --application vetorleads --tenant <id> [--tenant <id> ...] > /caminho/seguro/token
$C run --rm -T migrate python -m vetorml.cli list-clients | disable-client <nome> | delete-client <nome>
# Nova versão: mude VETORML_TAG no .env (preserva a imagem anterior), depois:
$C build api && $C run --rm migrate && $C up -d --no-deps api
```

O token de `create-client` aparece só uma vez (stdout); guarde-o no segredo do consumidor (ex.: `.env` da infra
como `VETORLEADS_VETORML_TOKEN`) e nunca em Git. Novas tabelas devem conceder à `vetorml_api` só o necessário,
na própria migração.

## 9. Reversão (preservando os dados)

```sh
cd /opt/infra-abrasil/gateway/vetorml
docker compose --env-file .env stop api                       # tira a API do ar; banco intacto
docker compose --env-file .env down                           # remove containers e rede interna; o volume fica
# Voltar a imagem: VETORML_TAG=<tag anterior> no .env; up -d --no-deps api
# Voltar o schema: docker compose --env-file .env run --rm migrate alembic downgrade <rev>   (após backup)
```

**Nunca** usar `down -v` nem `docker volume rm vetorml_pgdata`: apagam os dados. Restaurar backup:
`docker compose --env-file .env exec -T -u postgres db pg_restore -d vetorml --clean --if-exists < backups/daily/<data>/vetorml.pgdump`.

## 10. Estado final e pendências

- `vetorml-db-1` (healthy) e `vetorml-api-1` (healthy), imagem `vetorml-api:0.1.0`, revisão `0001_foundation`.
- Commit local no repositório `gateway/vetorml` (branch `main`, sem remoto) — **push não feito**, exige autorização
  e um repositório remoto (sugestão: `brasilgb/vetorml`).
- **Pendente (operador):** cron do backup — `40 2 * * * /opt/infra-abrasil/gateway/vetorml/scripts/backup.sh >> /var/log/vetorml-backup.log 2>&1`.
- Pendente: emitir a credencial real do VetorLeads quando a integração começar (próxima etapa).
- Pendente: decidir se o VetorML entra como submódulo da `infra-abrasil` depois de ter remoto.
- Aviso de depreciação do `TestClient` (Starlette sugere `httpx2`) — só na imagem de teste, sem impacto.
- Nenhum bloqueio encontrado.
