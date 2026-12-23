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

Use a separate install on the production server, not the laptop copy:

1. Copy the project **without** `.env` and without any Docker volumes.
2. Create a new `.env` from `.env.example`: new secrets, new admin password, **no `COMPOSE_FILE` line** and no
   `LAB_*` values. Set `AD_MODE=ldap`, `AD_HOSTS=dc1.genexservices.com`, `AD_BASE_DN`, `AD_BIND_DN`
   (`genexservices\svc-admgr`), `AD_BIND_PASSWORD`, `AD_UPN_SUFFIX`, `AD_DEFAULT_OU`, `AD_GROUPS_OU`.
3. Put the real CA certificate at `certs/ad-ca.pem`. If the server cannot resolve `dc1.genexservices.com`, add
   `extra_hosts: ["dc1.genexservices.com:172.23.28.50"]` to `backend` and `worker`.
4. `docker compose up -d --build`, sign in, **Test saved settings**, run a Check-only import, create one user in a
   test OU, then put HTTPS in front and set `COOKIE_SECURE=true`.

## Roles

| Role | Default permissions |
|------|---------------------|
| Admin (system) | everything, all OUs, cannot be edited or deleted |
| Supervisor | search, name check, create (single + bulk), enable/disable, reset password, unlock |
| Manager | search, name check, bulk check only, see all imports, audit log |

Admins can change Supervisor/Manager, add roles and limit any role to **OUs**: users with that role can then only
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
*Check + create*: optional columns `OU, Email, Department, Title, Office, Phone, Mobile, Company, EmployeeID,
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
| Upload CSV/XLSX or create request | Production Team (`request.create`) | name suggestions come from the naming rules; checks AD and open requests |
| Review / edit suggestion | SOC (`request.soc_edit`) | every edit is a new immutable version; edit after approval voids it |
| Confirm final version | Production Team (`request.confirm`) | names an exact version |
| Approve / reject | Production Approver (`request.approve`) | exact version; rejection needs a reason; approver != confirmer != requester |
| Provision | IT Admin (`request.provision`) | re-checks AD + approval, atomic claim, idempotent, verifies the result, stores GUID/SID/DN |

Accounts are created as `inetOrgPerson` and **production creation is blocked until the validation checklist is confirmed**
(Admin > inetOrgPerson validation, [docs/ad-validation](docs/ad-validation/inetOrgPerson-validation.md)).

Supervisor mapping (`/supervisors`) keeps assignment history. Password reset (`/password-reset`) is limited to assigned
employees (Supervisor) or the role's OU scope (Monitoring Team); the temporary password goes only to the requester's
e-mail via SMTP (`SMTP_*` in `.env`) and is never stored, logged or returned.

Tests: `docker compose exec backend python -m pytest -q`.

### Known gaps against the brief
Single domain only (multi-domain model not built yet); AD writes use LDAPS from the backend, not a Windows PowerShell worker;
no scheduled sync/monitoring/reports yet; no MFA enforcement for privileged roles. The previous `ad.import.create` bulk
creation path still exists for roles that hold it and bypasses the approval workflow: remove that permission from roles
other than Admin once the workflow is adopted. Existing databases keep their old `Supervisor` role permissions.
