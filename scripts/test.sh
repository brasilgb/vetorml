#!/bin/sh
# Suíte de testes em infraestrutura real e isolada: PostgreSQL+pgvector descartável em rede própria,
# sem volume persistente e sem tocar no VetorML de produção.
set -eu
cd "$(dirname "$0")/.."
NET=vetorml-test-net; DB=vetorml-test-db
WORK="$(mktemp -d /var/tmp/vetorml-test.XXXXXX)"
cleanup() { docker rm -f "$DB" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
cleanup; WORK="$(mktemp -d /var/tmp/vetorml-test.XXXXXX)"

for f in postgres_password vetorml_migrator_password vetorml_api_password vetorml_worker_password; do head -c 24 /dev/urandom | base64 | tr -d '/+=\n' > "$WORK/$f"; done
chown 999:999 "$WORK/postgres_password"; chown 10001:999 "$WORK"/vetorml_*; chmod 0440 "$WORK"/*

docker network create --internal "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" \
    -e POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password \
    -v "$WORK/postgres_password:/run/secrets/postgres_password:ro" \
    -v "$WORK/vetorml_migrator_password:/run/secrets/vetorml_migrator_password:ro" \
    -v "$WORK/vetorml_api_password:/run/secrets/vetorml_api_password:ro" \
    -v "$WORK/vetorml_worker_password:/run/secrets/vetorml_worker_password:ro" \
    -v "$PWD/db-init:/docker-entrypoint-initdb.d:ro" \
    pgvector/pgvector:0.8.0-pg17@sha256:40b404964359299eefdd5f8518facf1886c562848cf4de13b6eaf91cb70c2b87 >/dev/null
i=0; until docker exec "$DB" pg_isready -U postgres -d vetorml -h 127.0.0.1 -q; do i=$((i+1)); [ $i -lt 60 ] || exit 1; sleep 1; done

docker build -q --target test -t vetorml-api:test . >/dev/null
# Mesmos limites da produção para a API (1 CPU); /tmp em tmpfs como nos containers reais.
docker run --rm --network "$NET" --read-only --tmpfs /tmp:size=128m --cpus 2 --memory 2g \
    -e VETORML_DB_HOST="$DB" -e VETORML_DB_USER=vetorml_api \
    -e VETORML_DB_PASSWORD_FILE=/run/secrets/api -e VETORML_TEST_MIGRATOR_PASSWORD_FILE=/run/secrets/migrator \
    -e VETORML_TEST_WORKER_PASSWORD_FILE=/run/secrets/worker -e VETORML_PRELOAD_MODEL=false \
    -e VETORML_EVAL_REPORT=/tmp/eval-report.json \
    -v "$WORK/vetorml_api_password:/run/secrets/api:ro" -v "$WORK/vetorml_migrator_password:/run/secrets/migrator:ro" \
    -v "$WORK/vetorml_worker_password:/run/secrets/worker:ro" \
    vetorml-api:test python -m pytest -q -p no:cacheprovider tests "$@"
