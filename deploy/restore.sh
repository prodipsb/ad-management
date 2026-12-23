#!/usr/bin/env bash
# Restores a dump made by backup.sh.
#   deploy/restore.sh --file backups/db-....sql.gz --into SCRATCH_DB      verify into another database (safe)
#   deploy/restore.sh --file backups/db-....sql.gz --live --yes           REPLACES the live database
# A live restore stops backend and worker, drops and recreates the database, loads the dump, starts them again
# (the backend then applies any newer migrations itself). Everything written since the backup is lost.
# Environment: ENV_FILE (default .env) and COMPOSE_PROJECT_NAME are honoured.
set -euo pipefail
cd "$(dirname "$0")/.."
FILE=""; INTO=""; LIVE=0; YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --file) FILE=$2; shift 2;;
    --into) INTO=$2; shift 2;;
    --live) LIVE=1; shift;;
    --yes) YES=1; shift;;
    -h|--help) sed -n '2,8p' "$0"; exit 0;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
[ -r "$FILE" ] || { echo "--file FILE is required and must be readable" >&2; exit 2; }
if [ "$LIVE" = 1 ] && [ -n "$INTO" ]; then echo "use either --live or --into, not both" >&2; exit 2; fi
if [ "$LIVE" = 0 ] && [ -z "$INTO" ]; then echo "choose --into SCRATCH_DB (verify) or --live --yes (replace)" >&2; exit 2; fi
ENV_FILE=${ENV_FILE:-.env}; export COMPOSE_ENV_FILES=$ENV_FILE
getenv() { grep -m1 "^$1=" "$ENV_FILE" | cut -d= -f2-; }
DB_NAME=$(getenv DB_NAME); ROOT_PW=$(getenv DB_ROOT_PASSWORD)
[ -n "$DB_NAME" ] && [ -n "$ROOT_PW" ] || { echo "DB_NAME / DB_ROOT_PASSWORD not found in $ENV_FILE" >&2; exit 1; }
[[ "${INTO:-x}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "--into must be letters, digits, underscore" >&2; exit 2; }

gzip -t "$FILE"
if [ -f "$FILE.sha256" ]; then ( cd "$(dirname "$FILE")" && sha256sum -c "$(basename "$FILE").sha256" >/dev/null ) && echo "checksum ok" || { echo "CHECKSUM MISMATCH: the backup is damaged" >&2; exit 1; }
else echo "warning: no .sha256 next to the file; integrity not checked beyond gzip" >&2; fi

export MYSQL_PWD="$ROOT_PW"
sql() { docker compose exec -T -e MYSQL_PWD mariadb mariadb -uroot "$@"; }

if [ -n "$INTO" ]; then
  [ "$INTO" != "$DB_NAME" ] || { echo "--into must not be the live database; use --live" >&2; exit 2; }
  sql -e "DROP DATABASE IF EXISTS \`$INTO\`; CREATE DATABASE \`$INTO\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
  zcat "$FILE" | sql "$INTO"
  echo "restored into \`$INTO\`:"
  sql -N -e "SELECT CONCAT('  tables   : ', COUNT(*)) FROM information_schema.tables WHERE table_schema='$INTO';
             SELECT CONCAT('  triggers : ', COUNT(*)) FROM information_schema.triggers WHERE trigger_schema='$INTO';
             SELECT CONCAT('  schema   : ', version_num) FROM \`$INTO\`.alembic_version;"
  echo "drop it when done:  docker compose exec -T -e MYSQL_PWD mariadb mariadb -uroot -e 'DROP DATABASE \`$INTO\`'"
  exit 0
fi

[ "$YES" = 1 ] || { echo "refusing: a live restore replaces database '$DB_NAME'. Re-run with --yes to confirm." >&2; exit 1; }
if [ -t 0 ]; then
  read -r -p "Type the database name ($DB_NAME) to confirm: " typed
  [ "$typed" = "$DB_NAME" ] || { echo "not confirmed" >&2; exit 1; }
fi
echo "stopping backend and worker..."
docker compose stop backend worker
sql -e "DROP DATABASE \`$DB_NAME\`; CREATE DATABASE \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
zcat "$FILE" | sql "$DB_NAME"
echo "starting backend and worker..."
docker compose start backend worker
echo "restore finished. Sign in and check the audit log; Redis (queued jobs, one-time passwords) is not restored."
