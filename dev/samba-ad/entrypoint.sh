#!/bin/bash
# Provisions the lab domain on first start, then runs Samba in the foreground.
set -euo pipefail

REALM="${LAB_REALM:-GENEXLAB.LOCAL}"
DOMAIN="${LAB_DOMAIN:-GENEXLAB}"
HOST="dc"
FQDN="${HOST}.${REALM,,}"
DATA=/var/lib/samba
TLS="$DATA/tls"

if [ ! -f "$DATA/.provisioned" ]; then
  : "${LAB_ADMIN_PASSWORD:?LAB_ADMIN_PASSWORD must be set}"
  : "${LAB_SVC_PASSWORD:?LAB_SVC_PASSWORD must be set}"
  : "${LAB_USER_PASSWORD:?LAB_USER_PASSWORD must be set}"

  echo "Provisioning lab domain $REALM ..."
  rm -f /etc/samba/smb.conf
  samba-tool domain provision \
    --realm="$REALM" --domain="$DOMAIN" --host-name="$HOST" \
    --server-role=dc --dns-backend=SAMBA_INTERNAL --use-rfc2307 \
    --adminpass="$LAB_ADMIN_PASSWORD"

  echo "Creating lab CA and LDAPS certificate for $FQDN ..."
  mkdir -p "$TLS"
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -sha256 \
    -keyout "$TLS/ca.key" -out "$TLS/ca.pem" -subj "/CN=${DOMAIN} Lab CA" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
  openssl req -newkey rsa:2048 -nodes -sha256 -keyout "$TLS/key.pem" -out "$TLS/server.csr" -subj "/CN=$FQDN" 2>/dev/null
  printf "subjectAltName=DNS:%s,DNS:%s\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\n" \
    "$FQDN" "${REALM,,}" > "$TLS/ext.cnf"
  openssl x509 -req -in "$TLS/server.csr" -CA "$TLS/ca.pem" -CAkey "$TLS/ca.key" -CAcreateserial \
    -days 3650 -sha256 -out "$TLS/cert.pem" -extfile "$TLS/ext.cnf" 2>/dev/null
  chmod 600 "$TLS/key.pem" "$TLS/ca.key"

  add=$(printf '\ttls enabled = yes\n\ttls keyfile = %s/key.pem\n\ttls certfile = %s/cert.pem\n\ttls cafile = %s/ca.pem' "$TLS" "$TLS" "$TLS")
  awk -v add="$add" '{print} /^\[global\]/{print add}' /etc/samba/smb.conf > /tmp/smb.conf
  mv /tmp/smb.conf /etc/samba/smb.conf
  cp /etc/samba/smb.conf "$DATA/smb.conf"

  echo "Seeding OUs, groups, service account and test users ..."
  python3 /usr/local/bin/seed.py
  touch "$DATA/.provisioned"
fi

cp "$DATA/smb.conf" /etc/samba/smb.conf
mkdir -p /export
cp "$TLS/ca.pem" /export/ad-ca.pem
chmod 644 /export/ad-ca.pem

echo "Starting Samba AD DC ($FQDN)"
exec samba --foreground --no-process-group --debug-stdout
