# Windows PowerShell worker

The worker moves every Active Directory **write** out of the web application and onto a Windows host that runs
with the ActiveDirectory module under its own, narrowly delegated account. Accounts are created with
`New-ADObject -Type inetOrgPerson`, as the brief requires.

It is **optional and per domain**. A domain stays on direct LDAP writes (`write_mode = ldap`) until an administrator
switches it (Admin → AD workers).

## How it works

```
 backend (FastAPI)                                         Windows host
 ─────────────────                                         ─────────────────────────────
 write requested ─► ad_jobs row (no password)              Start-AdWorker.ps1 (scheduled task, gMSA)
                    password ─► Redis (Fernet, 10 min)  ◄── POST /api/v1/worker/claim   (HTTPS, long poll)
                    status: queued → claimed (lease)    ──► job + password
                                                        ◄── POST …/ack                  "I hold it"
                    status: running                         worker re-validates against ITS OWN allow-list
                                                            runs the ActiveDirectory cmdlets
                    status: done / failed               ◄── POST …/result
 reads ───────────► LDAPS (read-only account)
```

* **The worker only makes outbound HTTPS calls.** Nothing connects to the Windows host.
* **Reads stay on LDAPS** with a read-only account, so the web application no longer needs write rights in AD.
* **A claim is a lease.** The worker must acknowledge before it changes anything. A claim whose response was lost
  (crash, dropped connection) is never acknowledged and returns to the queue after 15 s, with its password. A job is
  therefore either not started or run by exactly one worker that is known to have received it.
* **Passwords never enter the database, the job payload, the audit log or either side's log.** The backend parks the
  password in Redis (encrypted, 10 minutes) and hands it to the claiming worker over TLS. It is dropped when the
  worker acknowledges. On the worker it becomes a `SecureString` immediately and the job object is cleared after
  use. (.NET strings cannot be wiped from memory; the password exists in the worker process only while a job runs.)
* **If no worker has been seen for 10 minutes, writes fail at once** with a clear message. Nothing is queued for later.
* **If a worker acknowledged a job but never reported**, the outcome is unknown. The backend says so; the existing
  provisioning flow reconciles on retry (it looks the account up by sAMAccountName rather than creating another).
* Switching a domain to worker mode is refused unless an active worker has contacted the server in the last 10 minutes.
  Mock domains cannot use a worker.

## The worker enforces its own limits

`config.psd1` on the Windows host is authoritative. A compromised or misconfigured backend cannot widen it:

| Setting | Effect |
|---|---|
| `AllowedOuRoots` | accounts are created only below these OUs; existing accounts are changed only below them |
| `AllowedGroupRoots` | groups are created, renamed, deleted and have their membership changed only below these containers (never a privileged name, never `adminCount=1`; deleting a non-empty group needs the job's `force`) |
| `AllowedObjectClasses` | default `inetOrgPerson` only; a job asking for `user` is refused |
| `RequiredSamPrefix`, `MaxSamLength` | default `genex.` and 20 |
| `PrivilegedGroups` | added to the built-in list (Domain/Enterprise/Schema Admins, Administrators, operators, DnsAdmins, …) that is always protected |

Also always refused: operations outside the six allowed ones, accounts with `adminCount = 1`, an existing
sAMAccountName (nothing is modified), and a `ServerUrl` that is not `https://`.

`create_user` order: create **disabled** (UAC 514) → set password → force change at next logon → enable → add to
groups. Any failure after creation removes the account again and reports whether the rollback worked. The result
includes an inspection built from LDAP (full `objectClass` chain, `objectCategory`, `sAMAccountType`, SID, UAC,
`pwdLastSet`) so the backend's existing post-creation verification still applies.

## Install

Requirements on the Windows host: Windows PowerShell 5.1, RSAT ActiveDirectory module, outbound HTTPS to the web
application, and a domain controller reachable on the usual AD ports.

1. **Service account.** Prefer a gMSA: `New-ADServiceAccount svc-adworker -DNSHostName <host>
   -PrincipalsAllowedToRetrieveManagedPassword <host>$`, then `Install-ADServiceAccount svc-adworker` on the host.
2. **Delegate only what is needed**, on the account OU(s) and groups OU, to that account. Do this deliberately and
   test it in the lab first; the installer does not do it for you. Typically: create and delete `inetOrgPerson`
   child objects; reset password; read/write the account-restrictions, lockout and the profile attributes the
   application sets; write `member` on the permitted groups. Do **not** add the account to any administrative group.
3. **Register the worker** in Admin → AD workers and copy the token (shown once).
4. **Install:** `.\Install-AdWorker.ps1 -ServiceAccount 'CORP\svc-adworker$' -WhatIf`, then without `-WhatIf`.
   It copies the files, locks down the folders, asks for the token (hidden input) and registers a startup task that
   restarts itself.
5. **Edit `C:\ProgramData\AdWorker\config.psd1`** (server URL, OUs, groups, a pinned DC), then
   `Start-ScheduledTask 'AD Control Center Worker'`. The worker appears as online within a minute.
6. In the web application: Admin → AD workers → **Send changes through the worker**. Complete the
   [inetOrgPerson validation](ad-validation/inetOrgPerson-validation.md) for the domain as before; the gate still applies.
7. After that you can reduce the backend's AD bind account to read-only.

Pin the worker's `Server` to the same DC (or site) the backend reads from, otherwise a freshly created account can
be briefly invisible to the backend's read. The backend uses the worker's own report for that short window.

Token rotation: Admin → AD workers → *Rotate token*; the old token stops working immediately. Put the new one in the
token file and restart the task. A worker whose token is rotated or disabled stops with an error in its log.

## Tests

* `backend/tests/test_worker.py`: queue atomicity, lease/ack, token handling, per-domain isolation, secrets, CSRF
  exemption scope, write-mode gate, `WorkerDirectory` flows.
* `worker/windows/tests/AdWorker.Tests.ps1` (Pester 5): allow-list, ordering, rollback, secret handling, protocol.
  Run in Linux with `mcr.microsoft.com/powershell`; the ActiveDirectory cmdlets are stubbed.
* `worker/windows/tests/integration/Run-StubWorker.ps1`: runs the real module against a live backend with an
  in-memory directory, to exercise the whole protocol including lost-claim redelivery.

**What these do not prove:** none of it ran against a real domain or on Windows PowerShell 5.1. The AD cmdlet
calls (parameter names, `New-ADObject -OtherAttributes` with `userAccountControl`, `Get-ADUser -Identity <guid>`
on `inetOrgPerson` objects, the delegation above) must be validated on a Windows DC in a lab before production use: follow [lab-validation.md](lab-validation.md) (it includes `worker/windows/tests/Lab-Preflight.ps1`, a read-only preflight with an opt-in throwaway-account write proof).
