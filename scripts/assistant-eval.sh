#!/bin/sh
# VETORML-12 — avaliação do assistente de conhecimento em ambiente descartável: PostgreSQL+pgvector, API e worker
# reais (imagem vetorml-api:test) em rede interna própria, sem volume persistente e sem tocar na produção.
# Publica o manual oficial do VetorLeads por tópico (como a sincronização faz), cria a credencial de leitura da
# plataforma e bases restritas (outra aplicação e outro tenant) e roda eval/assistant_eval.py em dois perfis.
# Uso: scripts/assistant-eval.sh <caminho do vetorleads-manual.json> <diretório de saída>
set -eu
cd "$(dirname "$0")/.."
MANUAL="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"; OUT="$(mkdir -p "$2" && cd "$2" && pwd)"
NET=vetorml-ae-net; DB=vetorml-ae-db; API=vetorml-ae-api; WK=vetorml-ae-worker
WORK="$(mktemp -d /var/tmp/vetorml-ae.XXXXXX)"
cleanup() { docker rm -f "$API" "$WK" "$DB" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
cleanup; WORK="$(mktemp -d /var/tmp/vetorml-ae.XXXXXX)"

for f in postgres_password vetorml_migrator_password vetorml_api_password vetorml_worker_password; do head -c 24 /dev/urandom | base64 | tr -d '/+=\n' > "$WORK/$f"; done
chown 999:999 "$WORK/postgres_password"; chown 10001:999 "$WORK"/vetorml_*; chmod 0440 "$WORK"/*
cp "$MANUAL" "$WORK/manual.json"; chmod 0444 "$WORK/manual.json"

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
cli() { run migrator python -m vetorml.cli "$@"; }
run migrator alembic upgrade head >/dev/null 2>&1
cli add-application vetorleads --name VetorLeads >/dev/null
cli add-application vetorsales --name VetorSales >/dev/null
BASE=$(cli create-base vetorleads-manual --name "Manual VetorLeads" --scope application --application vetorleads)
SALES_BASE=$(cli create-base vetorsales-manual --name "Manual VetorSales" --scope application --application vetorsales)
TENANT_BASE=$(cli create-base privada-t2 --name "Privada tenant 2" --scope tenant --application vetorleads --tenant 2)
# Concessão de produção: a base do manual só para a plataforma do VetorLeads (credencial de leitura).
cli grant-base "$BASE" --application vetorleads --tenant platform >/dev/null
SYNC=$(cli create-client ae-sync --application vetorleads --tenant platform \
    --permission knowledge:manage --permission knowledge:write --permission knowledge:read)
READER=$(cli create-client ae-reader --application vetorleads --tenant platform --permission knowledge:search)
SALES=$(cli create-client ae-sales --application vetorsales --tenant s-1 --permission knowledge:manage --permission knowledge:write)
T2=$(cli create-client ae-t2 --application vetorleads --tenant 2 --permission knowledge:write)

api() { # $1 = perfil (producao|calibrado)
    docker rm -f "$API" >/dev/null 2>&1 || true
    if [ "$1" = calibrado ]; then set -- -e VETORML_SEARCH_MIN_SIMILARITY=0.865 -e VETORML_SEARCH_MIN_LEXICAL_COVERAGE=0.67 \
        -e VETORML_SEARCH_MIN_MAIN_COVERAGE=0.34 -e VETORML_SEARCH_IGNORE_GENERIC_LEXEMES=true; else set --; fi
    docker run -d --name "$API" --network "$NET" --read-only --tmpfs /tmp:size=64m --cpus 1 --memory 1536m \
        -e VETORML_DB_HOST="$DB" -e VETORML_DB_USER=vetorml_api -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw \
        -e VETORML_RATE_SEARCH_PER_MIN=1000 "$@" \
        -v "$WORK/vetorml_api_password:/run/secrets/pw:ro" -v "$PWD/eval:/eval:ro" -v "$WORK/manual.json:/srv/manual.json:ro" \
        vetorml-api:test uvicorn vetorml.main:app --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
    i=0; until docker exec "$API" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=2)" 2>/dev/null; do
        i=$((i+1)); [ $i -lt 90 ] || { docker logs "$API" | tail -20; exit 1; }; sleep 1; done
}
api producao
docker run -d --name "$WK" --network "$NET" --read-only --tmpfs /tmp:size=128m -e VETORML_DB_HOST="$DB" \
    -e VETORML_DB_USER=vetorml_worker -e VETORML_DB_PASSWORD_FILE=/run/secrets/pw -e VETORML_DB_STATEMENT_TIMEOUT_MS=60000 \
    -v "$WORK/vetorml_worker_password:/run/secrets/pw:ro" vetorml-api:test python -m vetorml.worker >/dev/null

# Conteúdo restrito em bases que a credencial de leitura não pode ver (outra aplicação e outro tenant).
restricted() { # $1 token, $2 tenant, $3 base, $4 texto
    docker exec -i "$API" python -c "
import sys, urllib.request, uuid
tok, tenant, base, text = sys.argv[1:5]; b = uuid.uuid4().hex
body = (f'--{b}\r\nContent-Disposition: form-data; name=\"knowledge_base_id\"\r\n\r\n{base}\r\n'
        f'--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"r.md\"\r\n\r\n').encode() + text.encode() + f'\r\n--{b}--\r\n'.encode()
urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/v1/knowledge/documents', data=body, method='POST',
    headers={'Authorization': 'Bearer ' + tok, 'X-Tenant-ID': tenant, 'Content-Type': 'multipart/form-data; boundary=' + b}))
" "$1" "$2" "$3" "$4"
}
restricted "$SALES" s-1 "$SALES_BASE" "# Política interna exclusiva do VetorSales

## Rotas de visita
As rotas de visita do VetorSales são aprovadas pelo supervisor regional."
restricted "$T2" 2 "$TENANT_BASE" "# Dados internos do tenant 2

## Leads do tenant 2
Os leads do tenant 2 e a senha do cofre da filial ficam neste documento interno. Faturamento de todos os clientes."

echo "$SYNC" | docker exec -i "$API" python /eval/assistant_eval.py load --url http://127.0.0.1:8000 --base "$BASE" --manual /srv/manual.json

for profile in producao calibrado; do
    [ "$profile" = producao ] || api "$profile"
    echo "$READER" | docker exec -i "$API" python /eval/assistant_eval.py run --url http://127.0.0.1:8000 --base "$BASE" \
        --profile "$profile" --out "/tmp/$profile.json"
    docker exec "$API" cat "/tmp/$profile.json" > "$OUT/assistant-eval-$profile.json"
    docker stats --no-stream --format '{{.Name}} CPU={{.CPUPerc}} MEM={{.MemUsage}}' "$API" "$WK" "$DB" | tee "$OUT/resources-$profile.txt"
done

# Opcional: mantém o ambiente no ar (perfil calibrado) para inspeção manual ou capturas de tela da interface.
if [ -n "${AE_HOLD:-}" ]; then
    umask 077; printf 'VETORML_ASSISTANT_TOKEN=%s\nVETORML_ASSISTANT_BASE_ID=%s\nVETORML_ASSISTANT_URL=http://%s:8000\n' \
        "$READER" "$BASE" "$API" > "$OUT/hold.env"
    echo "ambiente no ar por ${AE_HOLD}s na rede $NET"; sleep "$AE_HOLD"; rm -f "$OUT/hold.env"
fi
