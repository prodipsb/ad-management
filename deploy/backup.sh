#!/usr/bin/env bash
# Consistent MariaDB backup (no downtime), optional encrypted copy of the configuration.
#   deploy/backup.sh [--dir DIR] [--keep N] [--with-config --passphrase-file FILE]
# Environment: ENV_FILE (default .env) and COMPOSE_PROJECT_NAME are honoured.
# The database holds AD service-account passwords encrypted with ENCRYPTION_KEY (in the env file), so the
# env file must be backed up too: --with-config does that, encrypted, and refuses to run without a passphrase.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=backups; KEEP=14; CONFIG=0; PASSFILE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR=$2; shift 2;;
    --keep) KEEP=$2; shift 2;;
    --with-config) CONFIG=1; shift;;
    --passphrase-file) PASSFILE=$2; shift 2;;
    -h|--help) sed -n '2,7p' "$0"; exit 0;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
ENV_FILE=${ENV_FILE:-.env}; export COMPOSE_ENV_FILES=$ENV_FILE
getenv() { grep -m1 "^$1=" "$ENV_FILE" | cut -d= -f2-; }
DB_NAME=$(getenv DB_NAME); ROOT_PW=$(getenv DB_ROOT_PASSWORD)
[ -n "$DB_NAME" ] && [ -n "$ROOT_PW" ] || { echo "DB_NAME / DB_ROOT_PASSWORD not found in $ENV_FILE" >&2; exit 1; }
if [ "$CONFIG" = 1 ]; then
  [ -n "$PASSFILE" ] && [ -r "$PASSFILE" ] || { echo "--with-config needs --passphrase-file FILE (readable)" >&2; exit 1; }
  command -v openssl >/dev/null || { echo "openssl is required for --with-config" >&2; exit 1; }
fi
case "$KEEP" in ''|*[!0-9]*) echo "--keep must be a number" >&2; exit 2;; esac

umask 077
mkdir -p "$DIR"
ts=$(date -u +%Y%m%dT%H%M%SZ)
out="$DIR/db-$ts.sql.gz"; tmp="$out.partial"
trap 'rm -f "$tmp"' EXIT

export MYSQL_PWD="$ROOT_PW"   # passed by name below, so it never appears in a process list
docker compose exec -T -e MYSQL_PWD mariadb \
  mariadb-dump -uroot --single-transaction --routines --triggers --events --hex-blob "$DB_NAME" | gzip -9 > "$tmp"
unset MYSQL_PWD

gzip -t "$tmp"
tailtxt=$(zcat "$tmp" | tail -n 3)   # captured first: grep -q in a pipeline can SIGPIPE its input under pipefail
case "$tailtxt" in *"Dump completed"*) ;; *) echo "dump looks incomplete; not keeping it" >&2; exit 1;; esac
mv "$tmp" "$out"; trap - EXIT
( cd "$DIR" && sha256sum "$(basename "$out")" > "$(basename "$out").sha256" )
echo "database: $out ($(du -h "$out" | cut -f1))"

if [ "$CONFIG" = 1 ]; then
  cfg="$DIR/config-$ts.tar.gz.enc"
  stage=$(mktemp -d); trap 'rm -rf "$stage"' EXIT   # fixed names inside the archive, whatever ENV_FILE was
  cp "$ENV_FILE" "$stage/.env"; cp -R nginx "$stage/nginx"; [ -d certs ] && cp -R certs "$stage/certs"
  tar -C "$stage" -czf - . | openssl enc -aes-256-cbc -pbkdf2 -salt -pass "file:$PASSFILE" -out "$cfg"
  rm -rf "$stage"; trap - EXIT
  echo "config  : $cfg (AES-256, contains secrets; keep the passphrase elsewhere)"
fi

# retention: keep the newest $KEEP database dumps (and their checksums / matching config bundles)
if [ "$KEEP" -gt 0 ]; then
  ls -1t "$DIR"/db-*.sql.gz 2>/dev/null | tail -n +$((KEEP+1)) | while read -r old; do
    base=${old%.sql.gz}; stamp=${base##*/db-}
    rm -f "$old" "$old.sha256" "$DIR/config-$stamp.tar.gz.enc"; echo "pruned  : $old"
  done
fi
