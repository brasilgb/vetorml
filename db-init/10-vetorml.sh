#!/bin/sh
# Roda uma única vez, na criação do volume, como superusuário do PostgreSQL.
# Cria o banco exclusivo, a extensão pgvector e duas credenciais separadas:
#   vetorml_migrator — dona do schema, usada por Alembic e pela CLI de administração;
#   vetorml_api      — só CONNECT/USAGE; cada migração concede o mínimo que a API precisa;
#   vetorml_worker   — processa a fila de ingestão (VETORML-02); privilégios também concedidos nas migrações.
set -eu

MIGRATOR_PASSWORD="$(cat /run/secrets/vetorml_migrator_password)"
API_PASSWORD="$(cat /run/secrets/vetorml_api_password)"
WORKER_PASSWORD="$(cat /run/secrets/vetorml_worker_password)"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    --set=migrator_pw="$MIGRATOR_PASSWORD" --set=api_pw="$API_PASSWORD" --set=worker_pw="$WORKER_PASSWORD" <<'SQL'
CREATE ROLE vetorml_migrator LOGIN PASSWORD :'migrator_pw';
CREATE ROLE vetorml_api LOGIN PASSWORD :'api_pw' CONNECTION LIMIT 40;
CREATE ROLE vetorml_worker LOGIN PASSWORD :'worker_pw' CONNECTION LIMIT 10;
CREATE DATABASE vetorml OWNER vetorml_migrator;
REVOKE ALL ON DATABASE vetorml FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE vetorml TO vetorml_migrator;
GRANT CONNECT ON DATABASE vetorml TO vetorml_api, vetorml_worker;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname vetorml <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA vetorml AUTHORIZATION vetorml_migrator;
GRANT USAGE ON SCHEMA vetorml TO vetorml_api;
ALTER ROLE vetorml_api IN DATABASE vetorml SET search_path = vetorml, public;
ALTER ROLE vetorml_worker IN DATABASE vetorml SET search_path = vetorml, public;
GRANT USAGE ON SCHEMA vetorml TO vetorml_worker;
ALTER ROLE vetorml_migrator IN DATABASE vetorml SET search_path = vetorml, public;
SQL
