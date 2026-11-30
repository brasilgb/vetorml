#!/bin/sh
# VETORML-02: cria o papel vetorml_worker num banco já existente (o db-init só roda na criação do volume).
# Idempotente. A senha vem de secrets/vetorml_worker_password (gere com scripts/generate-secrets.sh) e vai
# para o psql por stdin, nunca pela linha de comando.
set -eu
cd "$(dirname "$0")/.."
[ -s secrets/vetorml_worker_password ] || { echo "falta secrets/vetorml_worker_password" >&2; exit 1; }
{
  printf '\\set worker_pw '"'"'%s'"'"'\n' "$(cat secrets/vetorml_worker_password)"
  cat <<'SQL'
SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'vetorml_worker') AS create_role \gset
\if :create_role
CREATE ROLE vetorml_worker LOGIN CONNECTION LIMIT 10;
\endif
ALTER ROLE vetorml_worker PASSWORD :'worker_pw';
GRANT CONNECT ON DATABASE vetorml TO vetorml_worker;
ALTER ROLE vetorml_worker IN DATABASE vetorml SET search_path = vetorml, public;
\c vetorml
GRANT USAGE ON SCHEMA vetorml TO vetorml_worker;
SQL
} | docker compose --env-file .env exec -T -u postgres db psql -v ON_ERROR_STOP=1 -q -d postgres
echo "vetorml_worker ok"
