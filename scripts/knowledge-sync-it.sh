#!/bin/sh
# VETORML-11 — integração real VetorLeads → VetorML em ambiente descartável: PostgreSQL+pgvector, API e worker
# reais (imagem vetorml-api:test) numa rede interna própria, sem volume persistente e sem tocar na produção.
# Uso: scripts/knowledge-sync-it.sh <cópia do vetorleads com vendor/> [imagem de testes PHP]
set -eu
cd "$(dirname "$0")/.."
LEADS="$(cd "$1" && pwd)"; PHPIMG="${2:-vetorleads-test:php-gd}"
NET=vetorml-it-net; DB=vetorml-it-db; API=vetorml-it-api; WK=vetorml-it-worker
WORK="$(mktemp -d /var/tmp/vetorml-it.XXXXXX)"
cleanup() { docker rm -f "$API" "$WK" "$DB" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
cleanup; WORK="$(mktemp -d /var/tmp/vetorml-it.XXXXXX)"

for f in postgres_password vetorml_migrator_password vetorml_api_password vetorml_worker_password; do head -c 24 /dev/urandom | base64 | tr -d '/+=\n' > "$WORK/$f"; done
chown 999:999 "$WORK/postgres_password"; chown 10001:999 "$WORK"/vetorml_*; chmod 0440 "$WORK"/*

docker network create --internal "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password \
    -v "$WORK/postgres_password:/run/secrets/postgres_password:ro" \
    -v "$WORK/vetorml_migrator_password:/run/secrets/vetorml_migrator_password:ro" \
    -v "$WORK/vetorml_api_password:/run/secrets/vetorml_api_password:ro" \
    -v "$WORK/vetorml_worker_password:/run/secrets/vetorml_worker_password:ro" \
    -v "$PWD/db-init:/docker-entrypoint-initdb.d:ro" \
    pgvector/pgvector:0.8.0-pg17@sha256:40b404964359299eefdd5f8518facf1886c562848cf4de13b6eaf91cb70c2b87 >/dev/null
i=0; until docker exec "$DB" pg_isready -U postgres -d vetorml -h 127.0.0.1 -q; do i=$((i+1)); [ $i -lt 60 ] || exit 1; sleep 1; done
sleep 2

docker build -q --target test -t vetorml-api:test . >/dev/null
run() { # $1 = papel (migrator|api|worker), demais = comando
    role=$1; shift
    docker run --rm --network "$NET" --read-only --tmpfs /tmp:size=64m -e VETORML_DB_HOST="$DB" \
        -e VETORML_DB_USER="vetorml_$role" -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw -e VETORML_PRELOAD_MODEL=false \
        -v "$WORK/vetorml_${role}_password:/run/secrets/pw:ro" vetorml-api:test "$@"
}
run migrator alembic upgrade head >/dev/null 2>&1
run migrator python -m vetorml.cli add-application vetorleads --name VetorLeads >/dev/null
run migrator python -m vetorml.cli add-application vetorsales --name VetorSales >/dev/null
BASE=$(run migrator python -m vetorml.cli create-base vetorleads-manual --name "Manual VetorLeads" --scope application --application vetorleads)
SALES_BASE=$(run migrator python -m vetorml.cli create-base vetorsales-manual --name "Manual VetorSales" --scope application --application vetorsales)
run migrator python -m vetorml.cli grant-base "$BASE" --application vetorleads >/dev/null
run migrator python -m vetorml.cli grant-base "$SALES_BASE" --application vetorsales >/dev/null
SYNC=$(run migrator python -m vetorml.cli create-client it-leads-sync --application vetorleads --tenant platform \
    --permission knowledge:manage --permission knowledge:write --permission knowledge:read)
SEARCH=$(run migrator python -m vetorml.cli create-client it-leads-search --application vetorleads --tenant 1 \
    --permission knowledge:search --permission knowledge:read)
SALES=$(run migrator python -m vetorml.cli create-client it-sales --application vetorsales --tenant s-1 \
    --permission knowledge:manage --permission knowledge:write --permission knowledge:search --permission knowledge:read)
printf '%s\n' '# Política interna exclusiva do VetorSales' '' '## Rotas de visita' \
    'As rotas de visita do VetorSales são aprovadas pelo supervisor regional.' > "$WORK/sales.md"
chmod 0444 "$WORK/sales.md"

docker run -d --name "$API" --network "$NET" --read-only --tmpfs /tmp:size=64m -e VETORML_DB_HOST="$DB" \
    -e VETORML_DB_USER=vetorml_api -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw \
    -v "$WORK/vetorml_api_password:/run/secrets/pw:ro" -v "$WORK/sales.md:/srv/sales.md:ro" vetorml-api:test \
    uvicorn vetorml.main:app --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
docker run -d --name "$WK" --network "$NET" --read-only --tmpfs /tmp:size=128m -e VETORML_DB_HOST="$DB" \
    -e VETORML_DB_USER=vetorml_worker -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw -e VETORML_DB_STATEMENT_TIMEOUT_MS=60000 \
    -v "$WORK/vetorml_worker_password:/run/secrets/pw:ro" vetorml-api:test python -m vetorml.worker >/dev/null
i=0; until docker exec "$API" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2)" 2>/dev/null; do
    i=$((i+1)); [ $i -lt 90 ] || { docker logs "$API" | tail -20; exit 1; }; sleep 1; done
docker exec "$API" python -c "
import json, urllib.request
body = open('/srv/sales.md', 'rb').read(); b = '----it'
data = (f'--{b}\r\nContent-Disposition: form-data; name=\"knowledge_base_id\"\r\n\r\n$SALES_BASE\r\n'
        f'--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sales.md\"\r\n\r\n').encode() + body + f'\r\n--{b}--\r\n'.encode()
req = urllib.request.Request('http://127.0.0.1:8000/v1/knowledge/documents', data=data, method='POST', headers={
    'Authorization': 'Bearer $SALES', 'X-Tenant-ID': 's-1', 'Content-Type': f'multipart/form-data; boundary={b}'})
print('vetorsales doc', json.load(urllib.request.urlopen(req))['document']['id'])"

docker run --rm --network "$NET" -v "$LEADS:/app" -w /app \
    -e VETORML_IT_URL="http://$API:8000" -e VETORML_IT_BASE_ID="$BASE" -e VETORML_IT_SYNC_TOKEN="$SYNC" \
    -e VETORML_IT_SEARCH_TOKEN="$SEARCH" -e VETORML_IT_SALES_TOKEN="$SALES" \
    "$PHPIMG" php artisan test --compact tests/Feature/VetorMlKnowledgeIntegrationTest.php

# Banco: um documento ativo por tópico e nenhum fragmento fora da versão atual (sem embeddings duplicados).
docker exec -u postgres "$DB" psql -d vetorml -Atc "
SELECT 'documentos ativos=' || count(*) FILTER (WHERE deleted_at IS NULL) || ' excluídos=' || count(*) FILTER (WHERE deleted_at IS NOT NULL)
  FROM vetorml.knowledge_documents WHERE knowledge_base_id = $BASE;
SELECT 'fragmentos fora da versão atual=' || count(*) FROM vetorml.knowledge_chunks c
  JOIN vetorml.knowledge_documents d ON d.id = c.document_id
 WHERE c.document_version_id IS DISTINCT FROM d.current_version_id AND d.deleted_at IS NULL;
SELECT 'external_id ativos duplicados=' || count(*) FROM (SELECT external_id FROM vetorml.knowledge_documents
 WHERE deleted_at IS NULL AND knowledge_base_id = $BASE GROUP BY 1 HAVING count(*) > 1) x;
SELECT 'trabalhos com falha=' || count(*) FROM vetorml.knowledge_ingestion_jobs WHERE status = 'failed';"
docker logs "$API" 2>&1 | grep -c "$SYNC" | sed 's/^/token nos logs da API: /'
