# Backup and restore

## What must be backed up

| Item | Where | Why |
|---|---|---|
| MariaDB database | `deploy/backup.sh` → `db-<time>.sql.gz` | Users, roles, requests and their immutable versions, audit log, supervisor mappings, sync snapshots, domain settings |
| `.env` | `--with-config` → `config-<time>.tar.gz.enc` | Contains `ENCRYPTION_KEY`. **Without it the database backup cannot decrypt the stored AD service-account passwords** (they would have to be re-entered) and MFA secrets are lost |
| `certs/` and `nginx/` | same bundle | TLS keys and the AD CA |

Not backed up, on purpose: **Redis**. It holds only queued jobs, rate-limit counters and one-time initial passwords
that expire after an hour. After a restore, re-run any bulk import that was queued and issue a password reset for any
account whose initial password had not been collected.

## Taking a backup

```bash
echo "<long random passphrase>" > /root/.admgr-backup-pass && chmod 600 /root/.admgr-backup-pass
deploy/backup.sh --dir /var/backups/ad-management --with-config --passphrase-file /root/.admgr-backup-pass --keep 14
```

* No downtime: it uses a single consistent transaction (`--single-transaction`) and includes triggers (the
  immutability triggers on suggestion versions are part of the schema).
* The dump is verified (gzip test, "Dump completed" marker) before it replaces the temporary file, a `.sha256` is
  written next to it, files are mode 600, and old dumps beyond `--keep` are pruned together with their config bundle.
* `--with-config` refuses to run without a passphrase file: the bundle contains secrets and is always AES-256
  encrypted (`openssl enc -aes-256-cbc -pbkdf2`). Store the passphrase **separately** from the backups.
* The database password is handed to the container by name, never as a command-line argument.
* Ship the backup directory to another machine or storage account; a backup on the same disk is not a backup.

Read a bundle: `openssl enc -d -aes-256-cbc -pbkdf2 -pass file:PASSFILE -in config-….tar.gz.enc | tar -xzf - -C /some/dir`

## Verifying a backup (do this regularly)

```bash
deploy/restore.sh --file /var/backups/ad-management/db-<time>.sql.gz --into restore_check
```

Loads the dump into a scratch database next to the live one, prints the table and trigger counts and the migration
version, and touches nothing else. Drop it afterwards with the command it prints. A restore test that has never been
run is not a backup.

## Restoring over the live system

```bash
deploy/restore.sh --file /var/backups/ad-management/db-<time>.sql.gz --live --yes
```

It checks the checksum and the gzip stream **before** touching anything, asks you to type the database name (when run
interactively), stops backend and worker, drops and recreates the database, loads the dump, and starts the services
again. The backend then applies any migrations newer than the dump. Everything written after the backup is lost.

### Disaster recovery on a new host

1. Install Docker and clone the repository (see [deployment.md](deployment.md), steps 1 and 3).
2. Decrypt the config bundle into the project directory: restores `.env`, `certs/`, `nginx/`.
3. `docker compose up -d mariadb redis` and wait until healthy (an empty database is created from `.env`).
4. `deploy/restore.sh --file <dump> --live --yes`
5. `docker compose up -d --build`; sign in; check Admin → Domains, run **Test saved settings** per domain, and run a
   directory sync.

## Tested

The scripts were exercised end to end on an isolated throw-away stack (separate project name and volumes): backup
with config bundle, wrong-passphrase decryption failure, verification restore, deliberate data loss followed by a live
restore (users and a dropped table came back, both triggers present, backend healthy afterwards), refusal without
`--yes`, and refusal of a corrupted dump leaving the database untouched. Only on Ubuntu 22.04 with Docker 28 / Compose 2.39.
