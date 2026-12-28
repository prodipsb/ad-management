# Security overview and threat model

Scope: this application and its container stack. It manages accounts in Active Directory, so the AD service account
and the people who can use it are the assets that matter. Statements below describe what the code does today;
**Known gaps** at the end lists what it does not.

## Assets and trust boundaries

```
 Browser ──HTTPS──► nginx ──► frontend (Next.js)
                      └────► backend (FastAPI) ──► MariaDB   (state, audit, encrypted secrets)
                                │  └────────────► Redis      (jobs, rate limits, one-time secrets)
 worker (same image) ──────────┘──LDAPS──► domain controllers (service account)
                                └─SMTP/TLS─► Exchange (temporary passwords)
```

* Only nginx is exposed. Backend, frontend, MariaDB and Redis are on the private compose network.
* The backend trusts `X-Real-IP` / forwarded headers, which nginx overwrites from the real peer address. The backend
  port must never be published.
* Highest-value assets: the AD service-account credential, the ability to create/modify AD accounts, temporary
  passwords, the audit log, `ENCRYPTION_KEY`.

## Controls in place

**Authentication and sessions**
* Passwords hashed with Argon2; policy: 10+ characters with upper, lower and digit.
* Account lockout after 5 failures for 15 minutes; login rate limit of 20 per minute per client IP (Redis).
* Short-lived access token (15 min) and a 7-day refresh token that is **rotated on use** and stored only as a hash;
  presenting an already-used refresh token revokes all of that user's refresh tokens.
* Cookies are `HttpOnly`, `SameSite=Strict`, and `Secure` when `COOKIE_SECURE=true` (set it behind HTTPS).
* CSRF: double-submit token on every state-changing API call.
* Optional TOTP MFA per user. **Not enforced** for any role (see gaps).

**Authorisation**
* All checks happen on the server. Permissions are defined in code, roles are data. Each endpoint declares what it needs.
* Object-level: OU scope (a role's OU list) is applied to AD actions, synced-user views, reports, exports, password
  reset and group changes. Domain access is checked on every domain-bound call; a request, import, run or domain
  you may not use answers "not found", so identifiers cannot be probed.
* Separation of duties on provisioning (default on): the confirmer, approver and provisioner differ, and the
  requester cannot approve.
* Approvals bind to an exact immutable suggestion version. Any later edit supersedes confirmations and approvals.
  Immutability is enforced in the ORM **and** by MariaDB triggers.
* Account creation uses `inetOrgPerson` and is blocked per domain until an operator completes the validation
  checklist; the server re-runs the automated checks on confirmation.
* Group membership changes are limited to groups below the domain's groups OU and never touch administrative
  groups (Domain Admins, Enterprise Admins, Schema Admins, operators and similar).
* Group create/rename/delete (`ad.group.admin`) use the same boundary: only below the groups OU, never an administrative
  name or group, and never a group an open request or template still uses. The delegation needs *create/delete group
  objects* and full control on group objects **on the Groups OU only** (lab: `OU=Groups,OU=Genex`); grant nothing wider.

**Secrets**
* AD service-account passwords: Fernet-encrypted in the database with `ENCRYPTION_KEY`; never returned by any API.
* Initial passwords of provisioned accounts: generated server side, kept in Redis encrypted with a one-hour TTL,
  read-once (`GETDEL`), then gone. Reset passwords exist only in memory and in the e-mail to the requester: they are
  not stored, logged, put in the audit log or returned in a response. `password_resets` has no password column.
* Secrets come from environment variables, never from source. `.env` is git-ignored; `deploy/init-env.sh` writes it
  with mode 600 and generated values.
* Failures from SMTP and LDAP are recorded as the error class or a truncated message, not with credentials.

**Transport**
* LDAPS with certificate verification on by default (`certs/ad-ca.pem`); SMTP always validates certificates.
* Production override serves HTTPS only (TLS 1.2/1.3), HSTS, `X-Frame-Options: DENY`, `nosniff`, a limited CSP
  (`frame-ancestors`, `base-uri`, `form-action`, `object-src`), `Cache-Control: no-store` on all API responses.

**Input handling**
* SQL through SQLAlchemy with bound parameters; LDAP filter values escaped (`escape_filter_chars`); DNs built with
  RDN escaping.
* Uploads: size cap (5 MB), row cap (5000), parsed server side. Values starting with `= + - @` are neutralised in every
  CSV/Excel export.
* sAMAccountName rules (≤ 20, prefix) are enforced on the server independent of the UI.

**Accountability**
* Audit log of sign-ins, every workflow step, provisioning, resets (without secrets), settings and domain changes,
  group changes, report exports, manual sync starts and schedule changes, with actor, IP, target and result. Written by the application; there is
  no API to edit or delete entries.
* Sync history (including scheduled runs), password-reset log, supervisor assignment history and request decisions are append-only by design
  (rows are closed or superseded, not deleted).

## Threat model

| # | Threat | Mitigation | Residual risk |
|---|---|---|---|
| 1 | Stolen or guessed app credentials | Argon2, lockout, rate limit, short tokens, rotation with reuse detection | No MFA enforcement: a phished password is enough |
| 2 | One insider performs the whole provisioning chain | Separation of duties, version-bound approvals, audit | `SOD_ENFORCE` is an environment setting: whoever can edit `.env` on the host can switch it off, and that change is not audited by the application |
| 3 | Privilege escalation inside AD through this tool | Delegated, non-Domain-Admin service account; group changes limited to the groups OU and blocked for admin groups; OU scopes | The backend process holds the service-account credential, so a backend compromise equals that delegation. Keep the delegation minimal |
| 4 | Silent change of an approved name | Immutable versions (ORM + DB triggers); edits supersede approvals; AD re-checked at provisioning | A DBA with direct SQL can drop triggers |
| 5 | Leak of temporary passwords | Read-once Redis with TTL; reset passwords only by e-mail; never logged | Mail is as safe as the requester's mailbox; Redis is unauthenticated inside the compose network |
| 6 | Database backup theft | Stored AD passwords are encrypted; backups can be encrypted (`--with-config`) | The dump itself is not encrypted (it holds user data and the audit log); encrypt the backup volume or ship it over an encrypted channel |
| 7 | Tampering with the audit log | No edit/delete API; application-only writes | Not tamper-evident: anyone with database write access can alter rows. Forward audit events to an external log store if that matters |
| 8 | Cross-domain data access | Domain checks on every route, not-found answers, per-domain release gate | None known; covered by tests, but new endpoints must call the domain helper |
| 9 | CSRF / XSS | SameSite=Strict, CSRF token, React output escaping, restricted CSP directives | CSP does not restrict scripts (Next.js inline scripts); an XSS would run in the user's session |
| 10 | Injection (SQL, LDAP, CSV formula) | Parameterised queries, filter escaping, export neutralisation | — |
| 11 | Man in the middle to AD or Exchange | LDAPS + CA pinning file, SMTP certificate validation | An admin can switch certificate verification off per domain in the UI (visible in the audit log). Treat as a finding if seen |
| 12 | Denial of service | Login rate limit, upload caps, reset rate limits, one sync per domain, sync refuses mass removal | No general API rate limit; no WAF |
| 13 | Spoofed client IP in audit or rate limits | nginx overwrites forwarded headers; backend unpublished | Wrong if a second proxy is placed in front without `real_ip` configuration |
| 14 | Wrong domain targeted by mistake | Domain shown in the sidebar, per-record domain, per-domain gate | Operator attention |
| 15 | Supply chain | Lock file for the frontend, pinned Python ranges, minimal images, non-root containers | Base images and `mariadb:latest` are not pinned or scanned automatically; no SBOM |

## Hardening checklist for go-live

- [ ] HTTPS only (production override or terminating proxy); `COOKIE_SECURE=true`.
- [ ] `.env` mode 600, a copy in the secret store, never in git; `ADMIN_PASSWORD` line removed after first sign-in.
- [ ] Certificate verification **on** for every LDAPS domain; `certs/ad-ca.pem` is the domain CA only.
- [ ] Service account delegated to the managed OUs only, for `inetOrgPerson` creation and the listed attributes; not Domain Admin.
- [ ] Groups OU set for every domain; inetOrgPerson validation completed per domain.
- [ ] `ALLOW_DIRECT_BULK_CREATE` is `false` (default). It re-enables the old CSV path that creates accounts without
      SOC review or Production approval; if you turn it on, `ad.import.create` should be held by Admin only.
- [ ] Roles reviewed: `domain.manage`, `rbac.*`, `settings.manage` only for Admin; monitoring roles carry an OU scope.
- [ ] `SOD_ENFORCE=true`.
- [ ] Host firewall: only 80/443 inbound; MariaDB, Redis, backend not published (`docker compose ps` shows no host ports for them).
- [ ] MariaDB image pinned; automated backups running, copied off-host, and a restore verified.
- [ ] Docker logs or the audit log forwarded to your logging/SIEM if you have one.
- [ ] Host patched; Docker Engine supported; NTP on.

## Known gaps (not yet built)

* **MFA is optional, not enforced** for privileged roles.
* **AD writes run from the backend over LDAPS by default.** A domain can instead send writes to a Windows PowerShell
  worker ([worker.md](worker.md)) with its own scope limits, which lets the backend's AD account be read-only. This is
  opt-in per domain and was tested against stubbed AD cmdlets only, not a real Windows DC. Until a domain is
  switched, the write-capable service-account secret lives in the web application's trust zone.
* **Worker tokens** are bearer secrets (stored hashed, shown once, revocable). The worker endpoints are exempt from the
  CSRF check because they use no cookies. A stolen token lets its holder claim that domain's jobs, including the
  one-time password of a pending create or reset, so keep the token file readable by the service account only. The same token can also post security events for its domain, so a holder could inject false events (and therefore false alerts); events are allow-listed, size-capped and stored only for the token's own domain.
* **Event collection and alerting are optional and basic** ([alerts.md](alerts.md)): a fixed set of DC Security-log
  events, a handful of rules, e-mail only (no SIEM/webhook, no paging, no endpoint telemetry). Verified with stubbed
  events, not a real DC. Application events (web logins, resets) are in the audit log, not alerts.
* **Audit log is not tamper-evident** (rows can be changed by anyone with database access; forward it to a log store you
  trust). Entries carry a domain id from the upgrade that added it; older entries have none (filter shows only new ones).
  `audit.view` is global: it is not limited to the domains a person can otherwise use.
* **Redis has no password or TLS** and no persistence; acceptable only because it is not reachable from outside the
  compose network.
* **No automated dependency or image scanning** in this repository.
* **Legacy path:** direct CSV bulk creation (`ad.import.create`) bypasses the approval workflow. It is now **off by
  default** (`ALLOW_DIRECT_BULK_CREATE=false`, refused at upload, execute and in the worker); turning it back on is an
  explicit decision.
* **`ENCRYPTION_KEY` rotation** needs manual re-entry of secrets (no re-encryption tool).
* Production Active Directory behaviour of `inetOrgPerson` creation was verified on a lab Samba AD only; the checklist
  in `docs/ad-validation/` must be completed against the real domain before the first production write.

Report security issues to the system owner; do not open public tickets containing credentials or log extracts.

## Direct creation without approval

The permission `ad.user.create_direct` (Admin only by default) lets a user create accounts, one at a time or by bulk
import, without SOC review and approval. Everyone else uses Requests. `ALLOW_DIRECT_BULK_CREATE=true` still opens bulk
import to anyone with `ad.import.create` and should stay `false`.
