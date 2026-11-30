#!/bin/sh
# Valida um backup restaurando-o num PostgreSQL+pgvector DESCARTÁVEL (rede interna própria, sem volume).
# Não toca no banco de produção. Uso: scripts/restore-test.sh [backups/daily/AAAAMMDD/vetorml.pgdump]
set -eu
cd "$(dirname "$0")/.."
DUMP="${1:-/opt/infra-abrasil/backups/daily/$(date +%Y%m%d)/vetorml.pgdump}"
[ -s "$DUMP" ] || { echo "dump não encontrado: $DUMP" >&2; exit 1; }
NET=vetorml-restore-net; DB=vetorml-restore-db
cleanup() { docker rm -f "$DB" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup
docker network create --internal "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" -e POSTGRES_PASSWORD="$(head -c 18 /dev/urandom | base64 | tr -d '/+=')" \
    pgvector/pgvector:0.8.0-pg17@sha256:40b404964359299eefdd5f8518facf1886c562848cf4de13b6eaf91cb70c2b87 >/dev/null
i=0; until docker exec "$DB" pg_isready -U postgres -q 2>/dev/null; do i=$((i+1)); [ $i -lt 60 ] || exit 1; sleep 1; done
sleep 2
# Papéis e banco como no db-init (senhas aleatórias: o restore não precisa das reais).
docker exec -i "$DB" psql -v ON_ERROR_STOP=1 -q -U postgres <<'SQL'
CREATE ROLE vetorml_migrator LOGIN; CREATE ROLE vetorml_api LOGIN; CREATE ROLE vetorml_worker LOGIN;
CREATE DATABASE vetorml OWNER vetorml_migrator;
SQL
docker exec -i "$DB" pg_restore -U postgres -d vetorml --exit-on-error < "$DUMP"
docker exec -i "$DB" psql -v ON_ERROR_STOP=1 -U postgres -d vetorml -At <<'SQL'
SELECT 'revisao=' || version_num FROM vetorml.alembic_version;
SELECT 'vector=' || extversion FROM pg_extension WHERE extname = 'vector';
SELECT 'aplicacoes=' || count(*) FROM vetorml.applications;
SELECT 'credenciais=' || count(*) FROM vetorml.api_clients;
SELECT to_regclass('vetorml.knowledge_chunks') IS NOT NULL AS has_k \gset
\if :has_k
SELECT 'documentos=' || count(*) FROM vetorml.knowledge_documents;
SELECT 'fragmentos=' || count(*) FROM vetorml.knowledge_chunks;
SELECT 'modelo_ativo=' || name FROM vetorml.embedding_models WHERE active;
\endif
SELECT 'distancia=' || ('[1,2,3]'::vector <-> '[1,2,4]'::vector);
SQL
echo "restauração ok (banco descartável removido ao sair)"
