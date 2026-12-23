# Active Directory User Management System — Development Plan

**Stack:** Next.js (frontend) · FastAPI (backend) · MariaDB (database) · all services in Docker
**Date:** 2026-12-21

---

## 1. Goals

| # | Requirement | Notes |
|---|-------------|-------|
| 1 | Login system with Admin, Supervisor and Manager users | Admin manages roles and permissions (create, edit, delete) from an admin panel |
| 2 | Check whether a name exists in AD and suggest a free DisplayName | `Md. Arif Hossian` → if taken, also check `… 1`, `… 2`, … and suggest the next number |
| 3 | Create AD users one at a time and in bulk from CSV / Excel | With validation preview before anything is written to AD |
| 4 | Extra features to make it production-grade | See section 9 |

---

## 2. Architecture

```
                    ┌──────────────────────────── docker network ─────────────────────────────┐
 Browser ──HTTPS──► │  nginx (reverse proxy, TLS)                                              │
                    │     ├── /        → frontend  (Next.js, port 3000)                         │
                    │     └── /api     → backend   (FastAPI/uvicorn, port 8000)                 │
                    │                       │  │                                                │
                    │                       │  └──► redis (job queue, rate limits, cache)       │
                    │                       │            ▲                                      │
                    │                       │      worker (same backend image, runs bulk jobs)  │
                    │                       ▼            │                                      │
                    │                  mariadb  ◄────────┘                                      │
                    └───────────────────────┬──────────────────────────────────────────────────┘
                                            │ LDAPS :636 (service account)
                                            ▼
                                 Active Directory Domain Controller
```

**Containers**

| Service | Image | Purpose |
|---------|-------|---------|
| `nginx` | `nginx:stable-alpine` | TLS termination, single origin for UI + API (no CORS headaches) |
| `frontend` | custom (`node:22-alpine`, multi-stage, Next.js `standalone` output) | UI |
| `backend` | custom (`python:3.12-slim`) | REST API |
| `worker` | same image as backend, different command | Bulk imports, scheduled jobs, AD cache sync |
| `mariadb` | `mariadb:latest` | App data (pin a concrete tag such as `mariadb:11.x` before production so rebuilds are reproducible) |
| `redis` | `redis:7-alpine` | Job queue (ARQ), rate limiting, short-lived cache |
| `samba-ad` *(dev only)* | a Samba AD DC image | A real, disposable AD to develop and test against without touching production AD |

---

## 3. Tech choices

### Backend (FastAPI)
- **Python 3.12**, FastAPI, Pydantic v2, uvicorn
- **SQLAlchemy 2.0 (async)** + `asyncmy` driver, **Alembic** migrations
- **ldap3** for AD over **LDAPS** — LDAPS is mandatory: AD refuses to set `unicodePwd` (the password) over plain LDAP
- **ARQ** (async Redis queue) for background jobs — simpler than Celery and fits async FastAPI
- **pandas + openpyxl** for CSV / XLSX parsing and report export
- **argon2-cffi** for password hashing, **PyJWT** for tokens, **pyotp** for TOTP MFA
- **structlog** JSON logging, **pytest** + `httpx` for tests

### Frontend (Next.js)
- **Next.js (App Router) + TypeScript**
- **Tailwind CSS + shadcn/ui** components
- **TanStack Query** (server state), **TanStack Table** (user lists, import preview grid)
- **react-hook-form + zod** (forms + validation)
- `middleware.ts` for route protection; a `<Can permission="ad.user.create">` component to hide UI the user is not allowed to use (the backend still enforces every check)

### Database
- **MariaDB** with `utf8mb4` / `utf8mb4_unicode_ci` (names may contain non-ASCII characters)

---

## 4. Repository layout

```
ad-user-manager/
├── docker-compose.yml            # production-like
├── docker-compose.dev.yml        # hot reload, samba-ad, exposed ports
├── .env.example
├── nginx/
│   └── default.conf
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── alembic/
│   └── app/
│       ├── main.py
│       ├── core/          # config, security, permissions, logging
│       ├── db/            # session, base, models/
│       ├── schemas/       # pydantic models
│       ├── api/v1/        # routers: auth, users, roles, permissions, ad, imports, audit, reports
│       ├── services/
│       │   ├── ad/        # ldap connection pool, user ops, name suggestion, group ops
│       │   ├── imports/   # file parsing, validation, job execution
│       │   └── audit.py
│       ├── workers/       # ARQ worker + scheduled tasks
│       └── tests/
└── frontend/
    ├── Dockerfile
    ├── package.json
    └── src/
        ├── app/
        │   ├── (auth)/login/
        │   └── (app)/
        │       ├── dashboard/
        │       ├── ad-users/            # search, detail, create
        │       ├── imports/             # upload, preview, job progress, history
        │       ├── admin/users/         # app users
        │       ├── admin/roles/         # roles + permission matrix
        │       ├── admin/settings/      # AD connection, naming rules, templates
        │       ├── audit/
        │       └── reports/
        ├── components/
        ├── lib/            # api client, auth, permissions
        └── hooks/
```

---

## 5. Authentication and authorization

### 5.1 Login
- **Local accounts** stored in MariaDB (Argon2 hashes) — guarantees Admin can log in even if AD is down.
- **Optional AD login**: a user may be marked `auth_source = 'ad'`; login then does an LDAP bind with their AD credentials. Their app role still comes from this system (or from mapping an AD group → app role).
- **Tokens**: short-lived access JWT (15 min) + refresh token (7 days, rotated, stored hashed in DB so it can be revoked), both in `HttpOnly; Secure; SameSite=Strict` cookies. CSRF token on state-changing requests.
- **MFA (TOTP)** — required for Admin, optional for others.
- **Account lockout** after N failed attempts, login rate limit per IP in Redis.
- First-run: a seed command creates the first Admin with a forced password change.

### 5.2 RBAC model (dynamic, admin-managed)
Permissions are fixed strings defined in code (the code checks them); **roles are data** that Admin builds from those permissions. The three requested roles are seeded but fully editable.

**Permission catalogue (initial)**

| Group | Permissions |
|-------|-------------|
| AD users | `ad.user.view`, `ad.user.create`, `ad.user.edit`, `ad.user.disable`, `ad.user.enable`, `ad.user.delete`, `ad.user.reset_password`, `ad.user.unlock`, `ad.user.move` |
| AD groups | `ad.group.view`, `ad.group.manage_members` |
| Bulk import | `ad.import.upload`, `ad.import.execute`, `ad.import.view_all` |
| Approvals | `request.create`, `request.approve` |
| Admin | `rbac.role.manage`, `rbac.user.manage`, `settings.manage`, `template.manage` |
| Audit / reports | `audit.view`, `report.view`, `report.export` |

**Seeded roles (defaults Admin can change)**

| Role | Default rights |
|------|----------------|
| **Admin** | Everything |
| **Supervisor** | View/search AD, name check, create single + bulk users (inside allowed OUs), reset password, unlock, enable/disable |
| **Manager** | View/search AD, submit creation requests, approve requests, view reports and audit for own scope |

**OU scoping (recommended):** each role (or user) has a list of allowed OUs. A Supervisor for "Dhaka Branch" can only create/edit users under `OU=Dhaka,...`. This is the single most important control for a delegated AD tool.

Enforcement: a FastAPI dependency `require_permission("ad.user.create")` on every route, plus an OU check in the AD service layer.

---

## 6. AD integration

### 6.1 Connection
- One AD **service account** with *delegated* rights only on the managed OUs (create/modify user objects, reset password, manage membership of specific groups). **Not** Domain Admin.
- LDAPS (636) with the domain CA certificate mounted into the backend container; certificate validation **on**.
- Connection settings (DC hosts, base DN, bind DN, default OU, UPN suffix) editable in Admin → Settings; the bind password is encrypted at rest (Fernet key from env) and never returned by the API.
- Multiple DCs for failover (`ldap3.ServerPool`), connection pooling, timeouts.
- "Test connection" button in settings.

### 6.2 User creation sequence (one user)
1. Validate input and permissions (OU in scope).
2. Re-run uniqueness checks (DisplayName, CN in target OU, `sAMAccountName`, `userPrincipalName`, `mail`, `employeeID`).
3. `add` the object with `objectClass=user`, attributes, `userAccountControl=514` (disabled).
4. Set `unicodePwd` (generated or entered password, must meet domain policy).
5. Set `pwdLastSet=0` (must change at next logon) if chosen.
6. Enable: `userAccountControl=512`.
7. Add to groups.
8. On failure after step 3 → roll back (delete the half-created object) and report the exact step that failed.
9. Write audit log.

### 6.3 Name and login suggestion rules (requirement 2)

These rules come from the current script `users_suggest_script_Version-02.ps1`. The backend reproduces them exactly, so the web app gives the same answers the script gives today. The script's weak spots are fixed (see the end of this section). Every number below is a setting in Admin → Settings → Naming rules.

**Settings (current values from the script)**

| Setting | Value |
|---|---|
| Search base | `DC=genexservices,DC=com` (whole domain) |
| Login prefix | `genex.` |
| Max username length (after prefix) | `12` → the longest login is `genex.` + 12 = 18 chars, under AD's 20-char limit for sAMAccountName |
| Min username length | `8` (declared in the script but never used: **to confirm** whether it should be enforced) |
| Number separator | `""` (no space): `Papri Mondal` → `Papri Mondal1` |
| Numbering | first free number starting at 1 (fills gaps, the same as the script) |

**DisplayName**

1. Trim the input.
2. If no AD user has that DisplayName and no earlier row in the same batch has reserved it → keep it.
3. Otherwise try `Name1`, `Name2`, … and take the first one that is free in AD **and** not reserved in the batch.
4. Reserve the result for the rest of the batch.
5. Matching is case-insensitive (AD's own behaviour and the script's HashSet).

**Login (sAMAccountName)**

The login is always **generated, never typed in**. `RequestedLogin` in the output is the generated first choice.

1. Clean the names: remove everything except `a-z A-Z 0-9`, then lowercase.
2. Base = `firstname + lastname` (`paprimondal`).
3. If longer than 12 → `first initial + lastname` (`Shohan Hossain` = 13 chars → `shossain`).
4. If still longer than 12 → cut to 12.
5. `RequestedLogin` = `genex.` + base.
6. If it is taken (in AD or earlier in the batch) → append `1`, `2`, … up to `999`, cutting the base so that base + number stays at 12 or fewer (`genex.shossain1`).
7. Reserve the result for the batch.

**Status per row** (based on the login only, the same as the script; a renumbered DisplayName does not change it)

| Status | Meaning |
|---|---|
| `Available` | Requested login is free |
| `Suggested` | Requested login was taken; `SuggestedLogin` differs |
| `Invalid Input` | FirstName, LastName or DisplayName is empty |
| `No Available Display Name` | No free DisplayName up to suffix 9999 |
| `No Available LogOn` | No free login up to suffix 999 |

`DisplayNameExists` / `LogOnExists` = `Yes` if the requested value exists in AD (for the login, also if an earlier row in the batch already took it).

**How the backend does it faster than the script**

The script runs one `Get-ADUser` per candidate. A name with 20 existing copies costs 21 AD round-trips, multiplied by every row. The backend runs **one prefix search per name**, for example `(displayName=Papri Mondal*)` and `(sAMAccountName=genex.paprimondal*)`. It loads the taken values into a set and picks the first free number in memory. A 1 000-row file then needs about 2 000 queries instead of possibly tens of thousands. The numbers it picks are the same.

**Fixes to the script's weak spots** (each is a unit test)

| Script behaviour | Risk | Web app |
|---|---|---|
| On an AD query error, `Get-*Exists` returns `$false` ("does not exist") | When AD is unreachable, every name looks free and gets suggested, including taken ones | Fail closed: the row gets status `Error` and the job stops if AD is unreachable |
| Name pasted straight into `-Filter "DisplayName -eq '$DisplayName'"` | `O'Brien` breaks the query (which then hits the error case above) | Values escaped with `escape_filter_chars` |
| `[^a-zA-Z0-9]` strips every non-ASCII letter | A name written fully in Bangla gives an empty username → `genex.` | Row flagged `Invalid Input` ("cannot build login from name"); optional transliteration later |
| First name with no letters (e.g. only `.`) | Initial rule silently skipped | Same validation as above |
| Only DisplayName and sAM are checked | `CN` (the object name inside the OU) or `userPrincipalName` / `mail` may still collide at creation | Create mode also checks CN in the target OU, the UPN and the mail address |
| Results kept only in a CSV on the server | No history | Every run is stored as an import job with its rows (section 7) |

**Single check from the UI**

`GET /api/v1/ad/name-check?first_name=Papri&last_name=Mondal&display_name=Papri%20Mondal`

```json
{
  "displayName":   {"requested": "Papri Mondal",      "exists": true,  "suggested": "Papri Mondal1"},
  "login":         {"requested": "genex.paprimondal", "exists": false, "suggested": "genex.paprimondal"},
  "status": "Available",
  "existingMatches": [
    {"displayName": "Papri Mondal", "sAMAccountName": "genex.pmondal", "ou": "Dhaka/Finance", "enabled": true}
  ]
}
```

`existingMatches` lets the operator see whether the "duplicate" is actually the same person, who already has an account. The create form checks while you type (debounced 400 ms) and offers the suggestions with one click.

### 6.4 Bulk import (requirement 3)

The input matches the script's input file (`users.csv`). The output matches `AD-Login-Result.csv` column for column, so the people who use the script today get the same file.

**Sample output (as provided)**

| FirstName | LastName | DisplayName | SuggestedDisplayName | RequestedLogin | SuggestedLogin | Status | DisplayNameExists | LogOnExists |
|---|---|---|---|---|---|---|---|---|
| Papri | Mondal | Papri Mondal | Papri Mondal1 | genex.paprimondal | genex.paprimondal | Available | Yes | No |
| Udoy | Datta | Udoy Datta | Udoy Datta | genex.udoydatta | genex.udoydatta | Available | No | No |
| Shohan | Hossain | Shohan Hossain | Shohan Hossain | genex.shossain | genex.shossain1 | Suggested | No | Yes |

**Two bulk modes, sharing one engine**

1. **Check only.** Upload `FirstName, LastName, DisplayName` and get back exactly this file format (CSV or XLSX), with nothing written to AD. This reproduces the current workflow.
2. **Check + Create.** Same upload plus optional creation columns. After the preview is confirmed, the system creates the accounts using the *Suggested* values.

**Input columns**

| Column | Required | Notes |
|--------|----------|-------|
| `FirstName` | ✔ | `givenName` |
| `LastName` | ✔ | `sn` |
| `DisplayName` | ✔ | Required, as in the script; auto-numbered if taken → `SuggestedDisplayName` |

The login is generated from FirstName + LastName (6.3). It is not an input column.

**Result columns (added by the system):** `SuggestedDisplayName`, `SuggestedLogin`, `Status`, `DisplayNameExists`, `LogOnExists`, and in Create mode also `Result`, `Message`, `DistinguishedName`.

**Optional creation columns**

| Column | Required | Notes |
|--------|----------|-------|
| `Email` | – | Generated from pattern if empty |
| `EmployeeID` | recommended | Strongest duplicate check |
| `Department`, `Title`, `Office`, `Phone`, `Mobile`, `Company` | – | |
| `Manager` | – | sAMAccountName or EmployeeID of manager, resolved to DN |
| `OU` | – | Falls back to template/default OU; must be in user's allowed OUs |
| `Groups` | – | `;`-separated |
| `Template` | – | Name of a user template (see 9) |
| `Password` | – | Generated if empty (recommended) |
| `AccountExpires` | – | Date, for contractors |

**Flow — never writes to AD until the operator confirms:**

1. **Upload** `.csv` / `.xlsx` (size limit e.g. 5 MB / 5 000 rows; file type checked by content, not just extension).
2. **Parse + map columns** — header auto-matching with a manual mapping step if headers differ.
3. **Validate (dry run)** every row, results stored in `import_rows`:
   - required fields, formats (email, phone, dates)
   - duplicates **inside the file** and **against AD**
   - DisplayName numbering — computed **across the whole batch**, so two "Md. Arif Hossian" rows in one file get `… 2` and `… 3`, not both `… 2`
   - OU exists and is in scope, groups exist, manager resolvable
   - row status: ✅ ready / ⚠ warning (auto-fixed, e.g. renamed) / ❌ error
4. **Preview grid** — edit cells inline, re-validate, exclude rows, download error report.
5. **Execute** — queued as a background job in the worker; per-row result; live progress bar (polling or Server-Sent Events). One failing row never stops the batch.
6. **Result** — summary + downloadable report (created / skipped / failed with reason). Initial passwords, if generated, are offered **once** as a password-protected XLSX/ZIP and then discarded — never stored.
7. Optional: **approval step** before execute (Supervisor uploads → Manager approves).

---

## 7. Database schema (MariaDB)

```
app_users            id, username, email, full_name, password_hash, auth_source(local|ad),
                     is_active, mfa_secret_enc, failed_logins, locked_until, last_login_at,
                     must_change_password, created_at, updated_at
roles                id, name (unique), description, is_system, created_at, updated_at
permissions          id, code (unique, e.g. 'ad.user.create'), group_name, description
role_permissions     role_id, permission_id                          (PK both)
user_roles           user_id, role_id                                (PK both)
role_ou_scopes       id, role_id, ou_dn                              (allowed OUs)
refresh_tokens       id, user_id, token_hash, expires_at, revoked_at, user_agent, ip
ad_settings          id, name, hosts(json), base_dn, bind_dn, bind_password_enc, use_ssl,
                     upn_suffix, default_ou, naming_rules(json), number_gap_policy
user_templates       id, name, ou_dn, groups(json), attributes(json), password_policy(json)
import_jobs          id, uploaded_by, file_name, file_hash, status(uploaded|validated|
                     pending_approval|approved|running|done|failed|cancelled),
                     total, ok_count, warn_count, error_count, approved_by, approved_at,
                     created_at, started_at, finished_at
import_rows          id, job_id, row_no, raw(json), resolved(json), status, messages(json),
                     ad_dn, created_at
requests             id, type(create_user|disable_user|...), payload(json), requested_by,
                     status(pending|approved|rejected|done|failed), decided_by, decided_at, comment
audit_logs           id, actor_id, actor_ip, action, target_type, target_dn, before(json),
                     after(json), result(success|failure), message, created_at   -- append-only
ad_user_cache        object_guid (PK), sam, display_name, upn, mail, dn, ou, enabled,
                     last_logon, pwd_last_set, when_created, synced_at   -- for fast search & reports
notifications       id, user_id, type, payload(json), read_at, created_at
```

Indexes on `audit_logs(created_at)`, `audit_logs(target_dn)`, `ad_user_cache(display_name)`, `import_rows(job_id, status)`.
The DB user the app runs as has no `UPDATE`/`DELETE` grant on `audit_logs`.

---

## 8. API (v1) outline

| Area | Endpoints |
|------|-----------|
| Auth | `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/mfa/setup`, `POST /auth/mfa/verify`, `POST /auth/change-password` |
| App users | `GET/POST /admin/users`, `GET/PATCH/DELETE /admin/users/{id}`, `POST /admin/users/{id}/reset-password` |
| Roles | `GET/POST /admin/roles`, `GET/PATCH/DELETE /admin/roles/{id}`, `PUT /admin/roles/{id}/permissions`, `PUT /admin/roles/{id}/ou-scopes` |
| Permissions | `GET /admin/permissions` (catalogue, grouped) |
| AD lookup | `GET /ad/name-check`, `GET /ad/users?q=`, `GET /ad/users/{guid}`, `GET /ad/ous`, `GET /ad/groups?q=` |
| AD actions | `POST /ad/users`, `PATCH /ad/users/{guid}`, `POST /ad/users/{guid}/disable` · `/enable` · `/unlock` · `/reset-password` · `/move`, `PUT /ad/users/{guid}/groups` |
| Imports | `GET /imports/template?format=csv|xlsx`, `POST /imports` (upload), `POST /imports/{id}/mapping`, `POST /imports/{id}/validate`, `GET /imports/{id}/rows`, `PATCH /imports/{id}/rows/{row}`, `POST /imports/{id}/execute`, `GET /imports/{id}/progress`, `GET /imports/{id}/report` |
| Requests | `GET/POST /requests`, `POST /requests/{id}/approve` · `/reject` |
| Templates | CRUD `/templates` |
| Audit | `GET /audit?actor=&action=&from=&to=`, `GET /audit/export` |
| Reports | `GET /reports/{name}?format=json|xlsx` |
| Settings | `GET/PUT /settings/ad`, `POST /settings/ad/test` |
| Health | `GET /health` (liveness), `GET /health/ready` (DB + Redis + AD) |

OpenAPI docs at `/api/docs` (disabled or admin-only in production). The frontend API client is generated from the OpenAPI schema so types stay in sync.

---

## 9. Suggested extra features

Grouped by value. **P1** is recommended for v1.0; **P2/P3** later.

### User lifecycle
- **P1** Search & view AD users (name, sAM, email, employee ID, department) with detail page
- **P1** Enable / disable, unlock account, reset password (generate or set, force change at next logon)
- **P1** Edit attributes (title, department, phone, manager, office)
- **P1** Group membership management (add/remove, with allowed-groups list per role)
- **P2** Move user between OUs
- **P2** **Offboarding workflow**: disable → remove from groups (saved for restore) → move to "Disabled Users" OU → set description "Disabled by X on date, ticket #" → optional scheduled delete after N days
- **P2** Scheduled actions: "disable this account on 2027-03-31" (contract end)
- **P2** Bulk **update** and bulk **disable** from CSV (same preview/validate/execute engine)
- **P3** Account expiry management for contractors, with reminders

### Productivity
- **P1** **User templates** per department/role: default OU, groups, attributes, password rules — pick "Finance Officer" and most fields fill in
- **P1** Configurable naming rules (DisplayName, sAMAccountName, email patterns, max length, transliteration of non-ASCII characters)
- **P1** Downloadable CSV/XLSX import template
- **P2** Clone an existing user ("create a user like this one")
- **P2** Saved searches / quick filters

### Governance & security
- **P1** **Full audit log** — who did what, to which object, from which IP, before/after values; filter + export
- **P1** OU-scoped delegation per role
- **P1** MFA for admins, lockout, session list with "sign out everywhere"
- **P2** **Approval workflow** (maker-checker): requests from Manager/Supervisor approved by another role before they touch AD; configurable per action
- **P2** Email notifications (request submitted/approved, bulk job finished, new user welcome email to their manager)
- **P3** AD group → app role mapping (SSO-style login for staff)
- **P3** API keys for HR system integration (create users automatically from HR onboarding)

### Reporting & dashboard
- **P1** Dashboard: users created this week/month, pending requests, recent jobs, failed actions
- **P2** Reports (exportable XLSX/CSV): inactive users (no logon in 30/60/90 days), disabled users, locked accounts, passwords expiring soon, password never expires, users without manager/department, recently created/modified, group membership per user
- **P2** Periodic AD cache sync (every 15 min via worker) so search and reports are fast and don't hammer the DCs
- **P3** Scheduled reports emailed weekly

### Operations
- **P1** Health check page (DB, Redis, each DC reachable, LDAPS certificate expiry date)
- **P2** Multi-domain support (several `ad_settings` profiles)
- **P3** Dark mode, Bangla/English UI (i18n)

---

## 10. Security checklist

- LDAPS only, CA certificate validated; never plain LDAP 389 for writes
- Least-privilege AD service account, delegated on specific OUs only
- Secrets only via environment / Docker secrets — `.env` never committed; AD bind password encrypted at rest
- Escape every user value used in an LDAP filter or DN (`ldap3.utils.conv.escape_filter_chars`, `escape_rdn`)
- Generated passwords: cryptographically random, meet domain complexity, shown once, never stored or logged
- Argon2 for app passwords; MFA for admins; lockout + rate limiting
- HttpOnly/Secure/SameSite cookies + CSRF token; strict CORS (single origin via nginx)
- Every endpoint behind `require_permission`; OU scope enforced server-side, not only in the UI
- Upload hardening: size and row limits, content-type sniffing, formulas in XLSX treated as plain values; exported CSV/XLSX cells starting with `= + - @` are escaped (CSV-injection)
- Append-only audit log; logs scrub passwords and tokens
- Security headers in nginx (HSTS, CSP, X-Frame-Options)
- Dependency scanning (`pip-audit`, `npm audit`) and container image scanning in CI
- Back up MariaDB volume daily (`mariadb-dump` cron container or host job)

---

## 11. Docker setup

**`docker-compose.yml` (sketch)**

```yaml
services:
  nginx:
    image: nginx:stable-alpine
    ports: ["443:443", "80:80"]
    volumes:
      - ./nginx/default.conf:/etc/nginx/conf.d/default.conf:ro
      - ./certs:/etc/nginx/certs:ro
    depends_on: [frontend, backend]

  frontend:
    build: ./frontend
    environment:
      - NEXT_PUBLIC_API_BASE=/api
    depends_on: [backend]

  backend:
    build: ./backend
    command: uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers
    env_file: .env
    volumes:
      - ./certs/ad-ca.pem:/etc/ssl/ad-ca.pem:ro
    depends_on:
      mariadb: { condition: service_healthy }
      redis:   { condition: service_healthy }

  worker:
    build: ./backend
    command: arq app.workers.main.WorkerSettings
    env_file: .env
    volumes:
      - ./certs/ad-ca.pem:/etc/ssl/ad-ca.pem:ro
    depends_on: [backend]

  mariadb:
    image: mariadb:latest            # pin e.g. mariadb:11.x for production
    environment:
      MARIADB_DATABASE: ${DB_NAME}
      MARIADB_USER: ${DB_USER}
      MARIADB_PASSWORD: ${DB_PASSWORD}
      MARIADB_ROOT_PASSWORD: ${DB_ROOT_PASSWORD}
    command: --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci
    volumes: [mariadb_data:/var/lib/mysql]
    healthcheck:
      test: ["CMD", "healthcheck.sh", "--connect", "--innodb_initialized"]
      interval: 10s
      retries: 10

  redis:
    image: redis:7-alpine
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]

volumes:
  mariadb_data:
```

- `docker-compose.dev.yml` overrides: source mounted with hot reload (`uvicorn --reload`, `next dev`), ports exposed, adds the **Samba AD DC** container seeded with test OUs, groups and users (including `Md. Arif Hossian`, `… 1`, `… 3` to test numbering).
- Backend container entrypoint runs `alembic upgrade head` before starting.
- Containers run as non-root users; only nginx publishes ports.

---

## 12. Development phases

Estimates assume one full-stack developer; parallel frontend/backend work shortens them.

| Phase | Scope | Deliverable | Est. |
|-------|-------|-------------|------|
| **0. Foundation** | Repo, Docker Compose (all services + Samba AD for dev), FastAPI skeleton, Next.js skeleton, Alembic, CI (lint, type check, tests), `.env.example` | `docker compose up` brings up a working "hello" app on HTTPS | 1 week |
| **1. Auth & RBAC** | App users, login/logout/refresh, lockout, seed Admin + 3 roles + permission catalogue, roles/permissions CRUD + permission matrix UI, app-user management UI, `require_permission`, frontend route guard | Requirement 1 complete | 1.5 weeks |
| **2. AD core** | AD settings page + test connection, ldap3 service with LDAPS & pool, search users, OU & group browsers, **name-check + suggestion** (DisplayName, sAM, UPN, email), audit log foundation | Requirement 2 complete | 1.5 weeks |
| **3. Single user creation** | Create-user form with live name check, templates, password generation, group assignment, rollback on partial failure, OU scope enforcement, audit | Requirement 3a complete | 1 week |
| **4. Bulk import** | Template download, upload CSV/XLSX, column mapping, batch-aware validation, editable preview grid, ARQ job execution with progress, result report, one-time password file | Requirement 3b complete | 2 weeks |
| **5. Lifecycle & governance (P1 extras)** | Enable/disable/unlock/reset password, edit attributes, group membership, audit log UI + export, dashboard, MFA, health page | v1.0 release candidate | 2 weeks |
| **6. Hardening & release** | Security review, load test bulk import (e.g. 2 000 rows), backups, docs (admin guide, deployment guide), UAT against a test OU in real AD | **v1.0 in production** | 1 week |
| **7. v1.1+ (P2/P3)** | Approval workflow, notifications, offboarding, scheduled actions, reports + AD cache sync, bulk update/disable, multi-domain, HR API | Incremental releases | 3–5 weeks |

**v1.0 total: ~10 weeks.**

---

## 13. Testing strategy

- **Unit tests**: name-suggestion algorithm (bare name only, gaps, `… 10` vs `… 9` numeric sort, unrelated names like `Md. Arif Hossian Khan`, special characters, case differences, batch reservations), sAMAccountName 20-char truncation, CSV/XLSX parsing, permission checks
- **Integration tests**: backend against the Samba AD container and a MariaDB container in CI — create, rollback, group add, password set
- **API tests**: every endpoint for allowed and forbidden roles (a Manager must get 403 on role management)
- **E2E**: Playwright — login, create user with suggestion, upload sample file, fix errors in preview, run job
- **UAT**: a dedicated test OU in the real domain before go-live

---

## 14. Open questions to settle before Phase 1

1. **Sample file and script**: received (`AD-Login-Result.csv`, `users_suggest_script_Version-02.ps1`, sections 6.3–6.4). Still to confirm: should `MinUsernameLength = 8` be enforced (pad? reject?), and which extra columns does the creation file need (OU, department, groups…)?
2. **Exact role split** — is the approval flow (Manager approves Supervisor's requests) wanted in v1.0, or should all three roles act directly?
3. **Naming conventions** — sAMAccountName pattern (`firstname.lastname`? `employeeID`?), email domain, how to handle prefixes like "Md." in login names.
4. **Numbering policy**: the script fills the first free number (reuses gaps). Keep that, or switch to `max + 1` so a former employee's number is never reused? Disabled accounts count as taken in both cases.
5. **Password delivery** — generated + shown once, emailed to the manager, or set by the operator?
6. **Mailbox** — is Exchange / Microsoft 365 in use? Creating mailboxes needs Exchange PowerShell or Graph API, a separate integration.
7. **Hosting** — Linux server inside the domain network with LDAPS reachable to the DCs? Internal-only access or VPN?
8. **Scale** — number of AD users and typical bulk file size (affects cache sync and job design).
