#!/bin/sh
# Gera as senhas em secrets/ (uma vez). Não sobrescreve arquivos existentes.
# Donos: o container do PostgreSQL roda como uid 999; a API/migração como uid 10001.
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p secrets
gen() { [ -s "secrets/$1" ] || head -c 48 /dev/urandom | base64 | tr -d '/+=\n' | head -c 40 > "secrets/$1"; }
gen postgres_password
gen vetorml_migrator_password
gen vetorml_api_password
gen vetorml_worker_password
chown 999:999 secrets/postgres_password && chmod 0400 secrets/postgres_password
chown 10001:999 secrets/vetorml_migrator_password secrets/vetorml_api_password secrets/vetorml_worker_password
chmod 0440 secrets/vetorml_migrator_password secrets/vetorml_api_password secrets/vetorml_worker_password
chmod 0700 secrets
ls -ln secrets
