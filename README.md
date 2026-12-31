# AD User Manager

Create and manage Active Directory accounts: unique display-name and logon suggestions (the same rules as
`users_suggest_script_Version-02.ps1`), single and bulk creation from CSV/Excel, role-based access and a full audit log.

**Stack:** Next.js 15 · FastAPI · MariaDB · Redis + ARQ worker · nginx, all in Docker.

## Start

```bash
cp .env.example .env   # then fill in the secrets (see comments in the file)
docker compose up -d --build
```

Open http://localhost:8080 (change `HTTP_PORT` in `.env`). Sign in as `ADMIN_USERNAME` / `ADMIN_PASSWORD`;
you must choose a new password at first sign-in. The first admin is only created when the database is empty.

Out of the box `AD_MODE=mock`: the app uses a built-in test directory (stored in MariaDB) seeded with users that
reproduce `AD-Login-Result.csv` (`Papri Mondal`, `genex.shossain`, `Md. Arif Hossian`, `…1`, `…3`, a locked and a
disabled user), so everything can be tried without touching the domain.

## Connect to the real domain

1. Create a service account and **delegate** it, on the OUs this app manages only, the rights to: create/delete
   user objects, reset password, read/write `userAccountControl`, `pwdLastSet`, `lockoutTime` and the general
   user attributes. Also give it *Write Members* on the groups it may assign. It does not need Domain Admin.
2. Export the domain's root CA certificate (Base-64) to `certs/ad-ca.pem`.
3. In **AD settings**: mode `LDAP`, domain controllers, port `636`, LDAPS on, base DN, service account and password,
   UPN suffix, default OU and **Groups OU** (only groups below it can be assigned). **Save**, then **Test saved settings**.
4. Try a **Check only** import first; it never writes to AD.

LDAPS is required to set passwords. Plain LDAP (389) can search but AD refuses `unicodePwd` over it.

## Try the whole flow yourself
Step-by-step test with 50 sample employees against the lab domain: [docs/test-flow.md](docs/test-flow.md) (data: `docs/sample-data/requests-50.csv`).

## Lab Active Directory (laptop / development)

`docker-compose.dev.yml` adds `samba-ad`, a real AD-compatible domain controller (Samba, built from Debian
packages) so every feature can be tested against LDAP before production credentials are used.

| | |
|---|---|
| Domain | `genexlab.local` (NetBIOS `GENEXLAB`), base DN `DC=genexlab,DC=local` |
| DC name | `dc.genexlab.local`, LDAPS 636 with its own lab CA (verification stays on) |
| Service account | `GENEXLAB\svc-admgr`: **not** Domain Admin, delegated exactly like the production checklist |
| OUs | `Genex/Users/{Dhaka/{Finance,IT},Chattogram}`, `Disabled Users`, `Groups`, `Service Accounts` |
| Test users | the names from `AD-Login-Result.csv`, `Md. Arif Hossian`/`1`/`3`, one locked, two disabled |
| Passwords | `LAB_ADMIN_PASSWORD` (Administrator), `LAB_SVC_PASSWORD`, `LAB_USER_PASSWORD` (test users) in `.env` |
| From the laptop | `ldaps://localhost:1636`, CA file: `docker compose cp samba-ad:/export/ad-ca.pem .` |

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

On the laptop `.env` contains `COMPOSE_FILE=docker-compose.yml:docker-compose.dev.yml`, so a plain
`docker compose up -d` includes the lab. A **new** database is pointed at the lab automatically; an existing one is
switched in AD settings (mode LDAP, host `dc.genexlab.local`, bind `GENEXLAB\svc-admgr`).

Start the lab domain again from scratch (removes every lab account the tests created):

```bash
docker compose rm -sf samba-ad && docker volume rm ad-management_samba_data ad-management_samba_ca && docker compose up -d
```

The container runs `privileged` (Samba keeps NT ACLs in security xattrs). Lab only.

## Going to production

Use a separate install on the production server, not the laptop copy. The full procedure (preflight, generated
secrets, HTTPS, first start, upgrades, backup and restore) is in [docs/deployment.md](docs/deployment.md); security
properties, secret handling and the threat model are in [docs/security.md](docs/security.md); backups in
[docs/backup-restore.md](docs/backup-restore.md).

## Roles

| Role | Default permissions |
|------|---------------------|
| Admin (system) | everything, all OUs, cannot be edited or deleted |
| Supervisor | view assigned employees and reset their passwords only |
| SOC | search and name check, review naming suggestions, sync and monitoring views, alerts |

Admins can change Supervisor/SOC, add roles and limit any role to **OUs**: users with that role can then only
create or change accounts in those OUs (and below). A role with no OU list is unrestricted.

## Naming rules (from the PowerShell script)

* Display name: kept if free, otherwise the first free `Name1`, `Name2`, … (separator configurable).
* Logon: `genex.` + firstname+lastname (letters/digits only, lower case). If longer than 12 → initial+lastname,
  then cut to 12. If taken → `1`, `2`, … with the base shortened so the part after `genex.` stays at most 12.
* Status: `Available`, `Suggested`, `Invalid Input`, `No Available Display Name`, `No Available LogOn`.
* Within one file, names suggested for earlier rows count as taken.

Differences from the script, on purpose: an AD error stops the run instead of treating names as free; a name with
no A–Z/0–9 letters is reported as Invalid Input instead of producing `genex.`; logon uniqueness is checked against
every AD object (users, groups, computers), as AD itself requires; one AD search per name instead of one per number.

## Bulk import

*Check only*: upload `FirstName, LastName, DisplayName` → download the result in the exact
`AD-Login-Result.csv` format.
*Check + Preview*: optional columns `OU, Email, Department, Title, Office, Phone, Mobile, Company, EmployeeID,
Description, Groups (; separated), Template, Password`. Review and edit rows, run the check again, confirm.
Each name is re-checked immediately before its account is created. Generated passwords can be downloaded
**once** by the uploader (kept encrypted in Redis for 24 h).

## Operations

```bash
docker compose logs -f backend worker                   # logs
docker compose exec backend python -m pytest -q tests  # naming-rule unit tests
docker compose exec mariadb mariadb-dump -u root -p"$DB_ROOT_PASSWORD" admgr > backup.sql
```

* Migrations run on backend start (`alembic upgrade head`). New migration:
  `docker compose run --rm --user "$(id -u)" -v ./backend/alembic/versions:/app/alembic/versions backend alembic revision --autogenerate -m "..."`
* For HTTPS put TLS in front (or add a 443 server block to `nginx/default.conf`), then set `COOKIE_SECURE=true`
  and enable the HSTS header.
* `mariadb:latest` is what was asked for. Pin a concrete tag before production so rebuilds are reproducible.

## Layout

```
backend/app/
  api/            auth, admin (users/roles), ad, imports, misc (settings, templates, audit, dashboard)
  services/ad/    naming.py (script rules), ldap.py (real AD), mock.py (test directory)
  services/       provisioning.py, imports.py, audit.py
  workers/        ARQ worker: validate / execute import jobs
frontend/src/app/ Next.js pages
```

## Not built yet (from the plan, P2/P3)

Approval workflow, email notifications, offboarding and scheduled disable, reports (inactive/expiring users),
AD cache sync, bulk update/disable, multi-domain, HR API keys, sign-in via AD group mapping.


## Provisioning workflow (brief sections 5-9)

| Step | Role (permission) | Rule enforced on the server |
|---|---|---|
| Upload CSV/XLSX or create request | Admin (`request.create`) | name suggestions come from the naming rules; checks AD and open requests |
| Review / edit suggestion | SOC (`request.soc_edit`) | every edit is a new immutable version; edit after approval voids it |
| Confirm final version | Admin (`request.confirm`) | names an exact version |
| Approve / reject | a second Admin (`request.approve`) | exact version; rejection needs a reason; approver != confirmer != requester |
| Provision | Admin, not the approver (`request.provision`) | re-checks AD + approval, atomic claim, idempotent, verifies the result, stores GUID/SID/DN |

Accounts are created as `inetOrgPerson` and **production creation is blocked until the validation checklist is confirmed**
(Admin > inetOrgPerson validation, [docs/ad-validation](docs/ad-validation/inetOrgPerson-validation.md)).

Supervisor mapping (`/supervisors`) keeps assignment history. Password reset (`/password-reset`) is limited to assigned
employees (`password.reset.assigned`) or the role's OU scope (`password.reset.monitoring`); the temporary password goes only to the requester's
e-mail via SMTP (`SMTP_*` in `.env`) and is never stored, logged or returned.

Tests: `docker compose exec backend python -m pytest -q`.

### Multiple domains
Every AD domain is a row in `ad_settings` (name, connection, naming rules, OU defaults) and has **its own**
`inetOrgPerson` write release: a new domain can never create accounts until its checklist has been confirmed.
Provisioning requests, bulk imports, supervisor mappings and password-reset logs each belong to one domain, and
login-name uniqueness is checked per domain.

- **Access:** a user works only in the domains ticked on their account (Admin → App users). The permission
  `domain.manage` (Admin has it) sees all domains and may add, rename, disable, make default, or remove them.
  The server answers "not found" for a domain or request outside the caller's access, so ids cannot be probed.
- **Switching:** the sidebar shows a domain switcher when you have more than one; the choice is sent as `domain_id`
  and re-checked on every call. Requests, imports and resets keep the domain they were created in.
- **Disabling vs removing:** a disabled domain is refused for all work but keeps its history. Removal is only
  possible while nothing (requests, imports, supervisors, resets) references it.
- **Upgrade:** the migration turns the existing settings row into the default domain named `Default`, assigns all
  existing records to it and gives every existing user access to it. Rename it under Admin → Domains.
- **App sign-in with an AD password** (`auth_source = ad`) authenticates against the default domain.
- **Audit log:** only some entries (direct account creation, validation, settings and domain changes) record the
  domain so far; workflow steps can be traced through their request, which has a domain. The audit page cannot yet be
  filtered by domain and the dashboard's audit-derived counters are still installation-wide.
- **Test directory (mock mode):** several mock domains share one table, separated by their base DN.

### Directory sync
Per domain, the worker reads every user and group from AD into a local snapshot (read-only towards AD) and keeps
a history of every run: who or what started it, counts of users added/changed/removed, groups added/removed, and a
list of what changed (enabled/disabled, locked, moved, group membership; capped at 500 entries per run, counters exact).

- **Schedule:** Directory sync page → "Sync automatically" and an interval (5 min to 7 days). The worker checks
  every minute. **Sync now** starts a manual run. Only one run per domain at a time; a run that stays "running" for
  2 hours is treated as dead.
- **Safety:** a run applies in one transaction and only after AD answered completely. If it would mark more than
  half of the known users as removed (or AD returns none), it is refused and recorded as failed, because that
  points at a wrong base DN or a partial answer. A user with `sync.manage` can force the next run.
- **Removed accounts** are kept and flagged, never deleted, so history survives; they come back as "restored".
- **Permissions:** `sync.view` (history and the synchronised users, limited to the viewer's OU scope; scoped roles
  do not get the per-person change list) and `sync.manage` (run now, schedule). Existing roles are not changed on
  upgrade: grant them under Admin → Roles. New installs give `sync.view` to SOC.
- The snapshot covers the whole base DN, so built-in accounts (Administrator, Guest) appear in it.

### Monitoring and reports
**Monitoring** (per domain) lists findings with a severity and a link to the report behind each: sync never run /
failed / out of date, enabled privileged accounts (Domain Admins etc.), enabled accounts with no sign-in for N days
(30–365, default 90), locked accounts, accounts that never signed in, failed provisioning requests, requests idle
over 7 days, and, for people who may view the audit log, failed application sign-ins, locked application accounts and
failed password resets in the last 24 h (these three are application-wide, not per domain).

**Reports** (users, stale accounts, never signed in, privileged accounts, group membership, provisioning requests
with who confirmed/approved/provisioned, password resets, sync history, supervisor mappings) show a 200-row preview
and export to CSV, Excel and PDF (PDF: first 2,000 rows; all formats cap at 50,000 rows).

- Directory-based reports read the **last sync**, not live AD, and say when that was. `lastLogonTimestamp` in AD is
  only replicated every ~14 days, so "days since sign-in" can be that much too high; keep thresholds well above it.
- Each report needs its own data permission on top of `report.view` (e.g. `request.view` for provisioning requests,
  `audit.view` for password resets). Exporting needs `report.export` and is written to the audit log. A report the
  caller may not run answers "not found". User reports are limited to the caller's OU scope.
- Cells starting with `= + - @` are prefixed with `'` so exports cannot carry spreadsheet formulas. Reset reports
  never contain passwords.
- New installs give `monitoring.view` to SOC; `report.view`/`report.export` only to Admin. Existing roles are not changed on upgrade.
- Windows security events and e-mail alerts are optional and collected by the worker: see **Alerts** below.
  There is no webhook/SIEM output yet.

### Employee profile and group management
Find users → open a person for a profile: live AD attributes, groups, and (only where the viewer holds the
permission) their supervisor, provisioning requests and recent password resets. The **Groups** page lists groups
and their direct members (nested groups are not expanded). Users with `ad.group.admin` can **create, edit (rename,
description) and delete** groups there; nothing is pre-loaded.

- Adding or removing a member needs `ad.group.manage`, the person must be inside the caller's OU scope, and the
  domain must be one the caller may use. Each change is read back, is idempotent, and is audited with the domain.
- **Guard rails:** only groups *below the domain's configured groups OU* can be changed, and administrative groups
  (Domain Admins, Enterprise Admins, Schema Admins, Administrators, operators, DnsAdmins, Domain Controllers and
  similar) are refused even if they sit inside it. Such groups show as read-only. If the groups OU is left empty the
  whole domain counts as "below it", so keep it set (Admin → AD settings); the administrative-group list still applies.
- **Group administration** (`ad.group.admin`, default: Admin): scope and type are chosen at creation and
  cannot be changed. Names are validated (1–64 chars, no `\ / [ ] : ; | = , + * ? < > " @`) and administrative names are
  refused. Rename and delete are refused while an open request or a template lists the group; deleting a group that has
  members needs a second confirmation. Everything is audited with the domain. Needs the service account to be allowed to
  create/delete group objects below the Groups OU (the lab seed does this; for production see `docs/security.md`).
  In worker mode the same three operations run through the PowerShell worker, which enforces the same limits itself.
- Existing roles are not changed on upgrade: grant `ad.group.manage` and `ad.group.admin` under Admin → Roles.

### Windows PowerShell worker (optional)
Per domain, AD writes can run on a Windows host instead of in the backend: a PowerShell agent pulls jobs over HTTPS,
creates accounts with `New-ADObject -Type inetOrgPerson`, and enforces its own OU/group/class limits. Manage workers
under Admin → AD workers (permission `worker.manage`; grant it to roles on an existing install). Files are in
`worker/windows/`; before production follow the [lab validation checklist](docs/lab-validation.md); setup, protocol and limits are in [docs/worker.md](docs/worker.md).

### Windows security events and alerts (optional)
The worker can read lockouts, failed logons, account changes and group changes from the DCs; the backend turns them
into alerts (lockout bursts, password spray, privileged-group changes, unexpected account creation, collector
failures) shown under **Alerts** and e-mailed once for high/medium. Off by default, per domain; collected events are a
fixed allow-list. Details, set-up and limits: [docs/alerts.md](docs/alerts.md). Permissions `alert.view` / `alert.manage`
are not added to existing roles on upgrade.

### Known gaps against the brief
AD writes use LDAPS from the backend unless a domain is switched to the optional Windows PowerShell worker
(see below; not yet validated on a real Windows domain controller);
no webhook/SIEM alert output; no nested-group view; no MFA enforcement for privileged roles. Direct CSV bulk creation (`ad.import.create`) skips the approval workflow, so it is disabled by default
(`ALLOW_DIRECT_BULK_CREATE=false`); check-only imports still work and bulk creation goes through Requests. Existing databases keep their old role permissions: after an upgrade run `docker compose exec backend python -m app.seed --grant-default-permissions` (dry run, lists what the built-in roles are missing) and add `--apply` once you have reviewed it. It only adds, and never touches Admin or custom roles.
