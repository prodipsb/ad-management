# Lab Active Directory domain controller (Samba AD DC), for development and testing only.
FROM debian:bookworm-slim

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      samba samba-ad-dc samba-ad-provision winbind krb5-user ldb-tools python3-samba openssl ldap-utils ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh seed.py /usr/local/bin/

EXPOSE 389 636
ENTRYPOINT ["/bin/bash", "/usr/local/bin/entrypoint.sh"]
