#!/bin/sh
# VETORML-13 — integração real VetorOS/VetorSales → VetorML em ambiente descartável: PostgreSQL+pgvector, API e worker
# reais (imagem vetorml-api:test, perfil de busca publicado) e, para o VetorSales, um MySQL 8.4 descartável. Tudo numa
# rede interna própria, sem volume persistente e sem tocar na produção.
# Uso: scripts/platform-sync-it.sh <cópia da aplicação com vendor/> <vetoros|vetorsales> <imagem PHP> [mysql]
set -eu
cd "$(dirname "$0")/.."
APPDIR="$(cd "$1" && pwd)"; APP="$2"; PHPIMG="$3"; WITH_MYSQL="${4:-}"
OTHER=vetorleads
NET=vetorml-pit-net; DB=vetorml-pit-db; API=vetorml-pit-api; WK=vetorml-pit-worker; MY=vetorml-pit-mysql
WORK="$(mktemp -d /var/tmp/vetorml-pit.XXXXXX)"
cleanup() { docker rm -f "$API" "$WK" "$DB" "$MY" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
cleanup; WORK="$(mktemp -d /var/tmp/vetorml-pit.XXXXXX)"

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
if [ -n "$WITH_MYSQL" ]; then
    docker run -d --name "$MY" --network "$NET" -e MYSQL_ROOT_PASSWORD=root -e MYSQL_DATABASE=sales_representative_testing \
        --tmpfs /var/lib/mysql:size=1g mysql:8.4 >/dev/null
fi
i=0; until docker exec "$DB" pg_isready -U postgres -d vetorml -h 127.0.0.1 -q; do i=$((i+1)); [ $i -lt 60 ] || exit 1; sleep 1; done
sleep 2

docker build -q --target test -t vetorml-api:test . >/dev/null
run() { # $1 = papel (migrator|api|worker), demais = comando
    role=$1; shift
    docker run --rm --network "$NET" --read-only --tmpfs /tmp:size=64m -e VETORML_DB_HOST="$DB" \
        -e VETORML_DB_USER="vetorml_$role" -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw -e VETORML_PRELOAD_MODEL=false \
        -v "$WORK/vetorml_${role}_password:/run/secrets/pw:ro" vetorml-api:test "$@"
}
cli() { run migrator python -m vetorml.cli "$@"; }
run migrator alembic upgrade head >/dev/null 2>&1
cli add-application "$APP" --name "$APP" >/dev/null
cli add-application "$OTHER" --name "$OTHER" >/dev/null
# Mesmo desenho da produção: base do manual da aplicação, concessão só à plataforma e credenciais separadas.
BASE=$(cli create-base "$APP-manual" --name "Manual $APP" --scope application --application "$APP")
OTHER_BASE=$(cli create-base "$OTHER-interna" --name "Interna $OTHER" --scope application --application "$OTHER")
cli grant-base "$BASE" --application "$APP" --tenant platform >/dev/null
SYNC=$(cli create-client "$APP-manual-sync" --application "$APP" --tenant platform \
    --permission knowledge:manage --permission knowledge:write --permission knowledge:read)
READ=$(cli create-client "$APP-assistant-read" --application "$APP" --tenant platform --permission knowledge:search)
OTHER_TOKEN=$(cli create-client it-other --application "$OTHER" --tenant platform --permission knowledge:manage --permission knowledge:write)

docker run -d --name "$API" --network "$NET" --read-only --tmpfs /tmp:size=64m -e VETORML_DB_HOST="$DB" \
    -e VETORML_DB_USER=vetorml_api -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw -e VETORML_RATE_WRITE_PER_MIN=1000 \
    -e VETORML_SEARCH_MIN_SIMILARITY=0.865 -e VETORML_SEARCH_MIN_LEXICAL_COVERAGE=0.67 \
    -e VETORML_SEARCH_MIN_MAIN_COVERAGE=0.34 -e VETORML_SEARCH_IGNORE_GENERIC_LEXEMES=true \
    -v "$WORK/vetorml_api_password:/run/secrets/pw:ro" vetorml-api:test \
    uvicorn vetorml.main:app --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
docker run -d --name "$WK" --network "$NET" --read-only --tmpfs /tmp:size=128m -e VETORML_DB_HOST="$DB" \
    -e VETORML_DB_USER=vetorml_worker -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw -e VETORML_DB_STATEMENT_TIMEOUT_MS=60000 \
    -v "$WORK/vetorml_worker_password:/run/secrets/pw:ro" vetorml-api:test python -m vetorml.worker >/dev/null
i=0; until docker exec "$API" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2)" 2>/dev/null; do
    i=$((i+1)); [ $i -lt 90 ] || { docker logs "$API" | tail -20; exit 1; }; sleep 1; done
# Conteúdo restrito de outra aplicação (não pode aparecer para a aplicação testada).
docker exec -i "$API" python -c "
import sys, urllib.request, uuid
tok, base = sys.argv[1:3]; b = uuid.uuid4().hex
text = '# Cofre da filial\n\n## Segredo\nA senha do cofre da filial é 4321 e fica com o gerente regional.'
body = (f'--{b}\r\nContent-Disposition: form-data; name=\"knowledge_base_id\"\r\n\r\n{base}\r\n'
        f'--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"r.md\"\r\n\r\n').encode() + text.encode() + f'\r\n--{b}--\r\n'.encode()
urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/v1/knowledge/documents', data=body, method='POST',
    headers={'Authorization': 'Bearer ' + tok, 'X-Tenant-ID': 'platform', 'Content-Type': 'multipart/form-data; boundary=' + b}))
" "$OTHER_TOKEN" "$OTHER_BASE"

DBENV=""
if [ -n "$WITH_MYSQL" ]; then
    i=0; until docker logs "$MY" 2>&1 | grep -q "ready for connections.*port: 3306"; do i=$((i+1)); [ $i -lt 90 ] || exit 1; sleep 2; done
    DBENV="-e DB_HOST=$MY -e DB_USERNAME=root -e DB_PASSWORD=root"
fi
# shellcheck disable=SC2086
docker run --rm --network "$NET" -u 0 -v "$APPDIR:/app" -w /app --entrypoint php $DBENV \
    -e VETORML_IT_URL="http://$API:8000" -e VETORML_IT_BASE_ID="$BASE" -e VETORML_IT_OTHER_BASE_ID="$OTHER_BASE" \
    -e VETORML_IT_SYNC_TOKEN="$SYNC" -e VETORML_IT_READ_TOKEN="$READ" \
    "$PHPIMG" -d memory_limit=-1 vendor/bin/pest tests/Feature/VetorMlKnowledgeIntegrationTest.php

# Banco: um documento ativo por tópico e nenhum fragmento fora da versão atual (sem embeddings duplicados).
docker exec -u postgres "$DB" psql -d vetorml -Atc "
SELECT 'documentos ativos=' || count(*) FILTER (WHERE deleted_at IS NULL) || ' excluídos=' || count(*) FILTER (WHERE deleted_at IS NOT NULL)
  FROM vetorml.knowledge_documents WHERE knowledge_base_id = $BASE;
SELECT 'fragmentos fora da versão atual=' || count(*) FROM vetorml.knowledge_chunks c
  JOIN vetorml.knowledge_documents d ON d.id = c.document_id
 WHERE c.active AND c.document_version_id IS DISTINCT FROM d.current_version_id AND d.deleted_at IS NULL;
SELECT 'external_id ativos duplicados=' || count(*) FROM (SELECT external_id FROM vetorml.knowledge_documents
 WHERE deleted_at IS NULL AND knowledge_base_id = $BASE GROUP BY 1 HAVING count(*) > 1) x;
SELECT 'trabalhos com falha=' || count(*) FROM vetorml.knowledge_ingestion_jobs WHERE status = 'failed';"
docker logs "$API" 2>&1 | grep -c "$SYNC" | sed 's/^/token nos logs da API: /'
run migrator python -m vetorml.cli knowledge-stats --application "$APP"
