#!/usr/bin/env bash
# Creates .env from .env.example with freshly generated secrets. Never overwrites an existing file.
#   deploy/init-env.sh [--out FILE] [--https]
# --https sets COOKIE_SECURE=true (use when the site is served over HTTPS, which production must be).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=.env; HTTPS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT=$2; shift 2;;
    --https) HTTPS=1; shift;;
    -h|--help) sed -n '2,5p' "$0"; exit 0;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
[ -e "$OUT" ] && { echo "$OUT already exists; refusing to overwrite it (it holds the encryption key)." >&2; exit 1; }
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }

rand_hex()  { openssl rand -hex "$1"; }
fernet()    { openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n'; }              # 44 chars, url-safe base64 of 32 bytes
secret()    { openssl rand -base64 48 | tr '+/' '-_' | tr -d '=\n'; }
adminpw()   { printf '%sAa1' "$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | head -c 18)"; }  # meets the app's policy

umask 077
cp .env.example "$OUT"
setkv() { awk -v k="$1" -v v="$2" 'BEGIN{FS=OFS="="} $1==k && !d {print k "=" v; d=1; next} {print}' "$OUT" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"; }
setkv DB_PASSWORD "$(rand_hex 24)"
setkv DB_ROOT_PASSWORD "$(rand_hex 24)"
setkv SECRET_KEY "$(secret)"
setkv ENCRYPTION_KEY "$(fernet)"
setkv ADMIN_PASSWORD "$(adminpw)"
[ "$HTTPS" = 1 ] && setkv COOKIE_SECURE true
chmod 600 "$OUT"

cat <<MSG
Created $OUT (mode 600) with generated secrets.

  * ADMIN_PASSWORD in it is the one-time password for the first admin; you must change it at first sign-in.
    Delete that line once you have signed in: it is only used while the database is empty.
  * ENCRYPTION_KEY protects the stored AD service-account passwords. A database backup is useless without it:
    store a copy of $OUT in your password vault / secret store, separate from the database backups.
  * Next: edit AD_*, SMTP_* in $OUT as needed, then run deploy/preflight.sh.
MSG
