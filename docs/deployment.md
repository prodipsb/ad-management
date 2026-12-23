# Deployment guide

Everything runs in Docker (nginx, Next.js frontend, FastAPI backend, ARQ worker, MariaDB, Redis). The host only
needs Docker, so the same steps apply to any Linux distribution that can run it.

## Requirements

| | |
|---|---|
| Docker Engine | 24 or newer |
| Docker Compose | v2.24 or newer (the production override uses `!override`) |
| Host | 2 vCPU, 4 GiB RAM, 20 GiB disk (more for audit-log and backup retention); x86-64 or arm64 |
| Network (outbound) | LDAPS (636) to the domain controllers; SMTP submission (587/465) to Exchange |
| Network (inbound) | 443 (and 80 for the redirect) to the host. Nothing else: MariaDB, Redis, backend and frontend are **not** published |
| Clock | NTP-synchronised (TLS validation, token expiry, audit timestamps) |
| Certificates | A TLS certificate + key for the site; the domain's root CA certificate (PEM) for LDAPS |

**Distributions.** Developed and tested on Ubuntu 22.04. Debian, Ubuntu, RHEL / Rocky / AlmaLinux / CentOS Stream,
Fedora, SUSE and Amazon Linux run Docker Engine and are expected to work, but only Ubuntu has been exercised here.
Install Docker Engine from Docker's own repository for your distribution
(<https://docs.docker.com/engine/install/>); distribution-packaged Docker is often too old for Compose 2.24.
On RHEL-family hosts with SELinux enforcing, bind mounts may need the `:z` label; on hosts with `firewalld` or
`ufw`, open 80/443 only. Podman is not supported.

## 1. Check the host

```bash
git clone <repository> ad-management && cd ad-management
deploy/preflight.sh
```

It checks Docker/Compose versions, disk, memory, ports, clock sync and files, changes nothing, and exits non-zero
if a hard requirement is missing.

## 2. Create the configuration

```bash
deploy/init-env.sh --https        # writes .env (mode 600) with freshly generated secrets
$EDITOR .env                      # AD_*, SMTP_*, HTTP_PORT/HTTPS_PORT as needed
```

* Refuses to overwrite an existing `.env`.
* `ENCRYPTION_KEY` protects the AD service-account passwords stored in the database. **Keep a copy of `.env` in your
  secret store.** A database backup cannot be restored to a working system without it
  (see [backup-restore.md](backup-restore.md)).
* `ADMIN_PASSWORD` is the one-time password for the first admin; you must change it at first sign-in. Delete the
  line afterwards (it is only used while the database is empty).
* Do **not** copy `COMPOSE_FILE=...dev.yml` or any `LAB_*` value from a development machine.
* Leave `AD_MODE=mock` for the first start if you want to look around; switch to LDAP in the UI (Admin → Domains
  / AD settings) after step 4.

## 3. Certificates

```bash
mkdir -p certs/tls
cp fullchain.pem privkey.pem certs/tls/            # site certificate (chain first) and its key
chmod 600 certs/tls/privkey.pem
cp domain-root-ca.pem certs/ad-ca.pem              # CA that signed the domain controllers' LDAPS certificates
```

`TLS_CERT_DIR` in `.env` overrides `./certs/tls`. The HTTP→HTTPS redirect assumes the public HTTPS port is 443; if
you publish another port, terminate TLS on a load balancer instead (below).

## 4. Start

```bash
echo 'COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml' >> .env
docker compose up -d --build
docker compose ps                       # backend must become "healthy"
curl -sk https://localhost/api/health   # {"status":"ok","database":"ok","redis":"ok"}
```

The backend runs the database migrations and seeds roles/permissions on every start. Sign in at
`https://<host>/` as `ADMIN_USERNAME`.

**Behind a load balancer / external reverse proxy.** Use the base `docker-compose.yml` only (HTTP on `HTTP_PORT`,
bind it to localhost or a private interface) and terminate TLS on the proxy. Then: set `COOKIE_SECURE=true`; make the
proxy send `X-Real-IP` and `X-Forwarded-Proto: https`; and make nginx see the real client address (otherwise every
audit entry and login rate limit sees the proxy's IP) with `set_real_ip_from <proxy ip>; real_ip_header X-Forwarded-For;`
in `nginx/default.conf`. Never publish the backend port: the backend trusts the forwarded-address headers that nginx
sets.

## 5. Connect the domain

1. Create the delegated service account on the domain (rights in README → "Connect to the real domain"; it must be able
   to create `inetOrgPerson` objects, see `docs/ad-validation/`).
2. Admin → **Domains** → add the domain (or edit **AD settings** for the existing one): LDAPS, port 636, certificate
   verification **on**, base DN, service account, UPN suffix, default OU, **groups OU**. Use **Test saved settings**.
3. Run the **inetOrgPerson validation** (Admin → inetOrgPerson validation) for that domain: account creation stays
   blocked until you confirm it. Repeat for every domain.
4. Give people access: Admin → App users → roles **and** domains. Grant new permissions to existing roles (see
   "Upgrading").
5. Set `SMTP_*` in `.env` (there is no UI for it) for temporary-password delivery, then `docker compose up -d backend worker`.
   Password reset refuses to run without it.
6. Directory sync page: switch **Sync automatically** on for each domain.
7. After upgrading an existing install, run `python -m app.seed --grant-default-permissions` in the backend container (dry run) and review it; add `--apply` to grant missing default permissions to the built-in roles.
8. Optional: run AD writes on a Windows PowerShell worker instead of in the backend ([worker.md](worker.md)). Grant `worker.manage` to the roles that should manage it (existing installs do not get new permissions automatically).

## Operating

| Task | Command |
|---|---|
| Status | `docker compose ps` |
| Logs | `docker compose logs -f backend worker nginx` (rotated: 5 × 10 MB per service with the prod override) |
| Restart one service | `docker compose restart backend` |
| Health | `GET /api/health`; backend container health check; `docker compose ps` |
| Backup | `deploy/backup.sh --with-config --passphrase-file …` ([details](backup-restore.md)); schedule it |
| Shell into the DB | `docker compose exec mariadb mariadb -uroot -p` |

Example cron (daily 02:15, keep 14):
`15 2 * * * cd /opt/ad-management && deploy/backup.sh --dir /var/backups/ad-management --with-config --passphrase-file /root/.admgr-backup-pass --keep 14 >> /var/log/admgr-backup.log 2>&1`
Copy the backup directory off the host.

### Upgrading

```bash
deploy/backup.sh --with-config --passphrase-file …   # always first: migrations only go forward
git pull
docker compose build --pull
docker compose up -d
docker compose logs --tail=50 backend                # migration output; backend must be healthy
```

* **New permissions are not added to existing roles automatically** (roles are data you manage). After an upgrade
  that adds permissions, grant them under Admin → Roles. Permissions introduced so far and the roles that get them on
  a *new* install: `request.*` (workflow roles), `supervisor.*`, `password.reset.*`, `ad.validation.manage`,
  `domain.manage` (Admin), `sync.view` / `sync.manage`, `monitoring.view`, `report.view` / `report.export`,
  `ad.group.manage` (IT Admin). Admin always has everything.
* **Rollback:** database migrations have no tested downgrade path. To roll back, check out the previous version and
  restore the backup taken before the upgrade (`deploy/restore.sh --live`). Anything written after that backup is lost.
* Pin the MariaDB image (`mariadb:11.4` for example) in `docker-compose.yml` before going live: `latest` can jump a
  major version on a rebuild.

### Rotating secrets

| Secret | Effect and procedure |
|---|---|
| `SECRET_KEY` | Signs sessions. Change it, `docker compose up -d`; everyone must sign in again. |
| `ENCRYPTION_KEY` | Encrypts stored AD service-account passwords and MFA secrets. There is no re-encryption tool: after changing it, re-enter each domain's service-account password in the UI, and users with MFA must re-enrol. Do this only if the key leaked. |
| AD service-account password | Change in AD, then in Admin → AD settings for each domain. |
| Database passwords | Change in MariaDB (`ALTER USER`) **and** in `.env`, then `docker compose up -d`. |
| `SMTP_PASSWORD` | Change in `.env`, `docker compose up -d backend worker`. |

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Backend stays "starting", logs show a migration error | Database unreachable or credentials changed in `.env` after the volume was created; the MariaDB users are only created on first start. |
| "Cannot connect or bind to AD" | Wrong host/port, firewall, service-account password, or the DC certificate is not signed by `certs/ad-ca.pem` (turn verification off only to diagnose, never in production). |
| Domain resolves from the host but not from the container | Add `extra_hosts` for the DC to `backend` and `worker`, or fix the Docker DNS (`dns:` in the compose file). |
| Account creation refused: "validation" | The domain's inetOrgPerson checklist has not been confirmed (by design). |
| Password reset refuses | `SMTP_HOST` empty, or the signed-in user has no e-mail address. |
| Everyone shows the same IP in the audit log | Proxy headers not forwarded (see "Behind a load balancer"). |
| Sync "Refusing to apply" | More than half the known users would disappear: check the base DN and service account first; force only if intended. |
| 502 from nginx after recreating containers | nginx cached old container addresses: `docker compose restart nginx`. |
