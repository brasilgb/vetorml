#!/bin/sh
# Backup diário do banco vetorml no mesmo padrão de scripts/backup-mysql.sh da infra:
# backups/daily/<AAAAMMDD>/vetorml.pgdump (formato custom do pg_dump) + SHA256SUMS-vetorml.
# Cron sugerido (host): 40 2 * * * /opt/infra-abrasil/gateway/vetorml/scripts/backup.sh >> /var/log/vetorml-backup.log 2>&1
set -eu
cd "$(dirname "$0")/.."
DEST="/opt/infra-abrasil/backups/daily/$(date +%Y%m%d)"
mkdir -p "$DEST"
FILE="$DEST/vetorml.pgdump"
echo "[$(date '+%F %T')] backup vetorml em $FILE"
docker compose --env-file .env exec -T -u postgres db pg_dump -d vetorml -Fc > "$FILE.tmp"
# Só aceita o dump se o pg_restore conseguir ler o índice.
docker compose --env-file .env exec -T -u postgres db pg_restore --list < "$FILE.tmp" > /dev/null
mv "$FILE.tmp" "$FILE"
(cd "$DEST" && sha256sum vetorml.pgdump > SHA256SUMS-vetorml)
echo "[$(date '+%F %T')] ok ($(du -h "$FILE" | cut -f1)); a retenção é a do backup-mysql.sh (pastas diárias)"
