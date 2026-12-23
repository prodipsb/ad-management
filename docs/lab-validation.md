# Lab validation checklist (Windows DC, worker, events, mail)

Written for the person who will run the first real tests. Everything in this repository was verified against a Samba
AD lab, stubbed AD cmdlets and sample event XML only. **None of the Windows-specific behaviour has been proven.**
Work through this in a lab domain (or a dedicated test OU) and record the result of every line. Do not enable
production writes until sections 1 to 6 are all ticked.

Rules for the test: use a lab domain or a throwaway OU; never put a real person's data in test accounts; never paste a
real password or the worker token into tickets, chat or this file; stop and ask if a step would touch production.

## 0. Prepare

- [ ] A lab domain (or an isolated OU such as `OU=WorkerTest`) and a test group `WorkerTestGroup` inside the groups OU.
- [ ] A Windows Server (or domain-joined host) with **Windows PowerShell 5.1** and RSAT ActiveDirectory.
- [ ] The web app reachable over **HTTPS with a certificate the Windows host trusts** (`https://…/api/health` opens).
- [ ] In the web app: a domain in `ldap` mode with read-only bind, `object_class = inetOrgPerson`, groups OU set.
- [ ] A gMSA (or a dedicated service account) for the worker, **not** a member of any administrative group.

## 1. Delegation (least privilege)

Delegate to the worker account on the test OU only, then confirm the worker works **without** any more rights than
this. Record exactly what you delegated; that list becomes the production runbook.

- [ ] Create and delete `inetOrgPerson` child objects in the OU.
- [ ] Reset password; read/write account restrictions (enable/disable, change at next logon) and lockout (unlock).
- [ ] Read/write the profile attributes the app sets (displayName, givenName, sn, mail, department, title,
      physicalDeliveryOfficeName, telephoneNumber, mobile, company, employeeID, description, userPrincipalName).
- [ ] Write `member` on `WorkerTestGroup` only.
- [ ] Negative test: the account **cannot** change a Domain Admins member, create objects outside the OU, or reset a
      password outside it.

## 2. Preflight script (read-only)

On the Windows host, as the worker account (e.g. `psexec -u 'LAB\svc-adworker$' …` or a scheduled task):

```powershell
.\worker\windows\tests\Lab-Preflight.ps1 -ConfigPath C:\ProgramData\AdWorker\config.psd1
```

- [ ] Every line is `[ OK ]`: PowerShell 5.1, module, DC reachable, OUs and groups exist, schema has `inetOrgPerson`,
      backend HTTPS trusted, token file readable. Any `[FAIL]` is fixed before continuing.

## 3. Prove the exact AD calls (creates and deletes one test account)

```powershell
.\worker\windows\tests\Lab-Preflight.ps1 -ConfigPath C:\ProgramData\AdWorker\config.psd1 -ProveWrites `
    -TestOu 'OU=WorkerTest,DC=lab,DC=local' -TestGroup 'CN=WorkerTestGroup,OU=Groups,DC=lab,DC=local'
```

- [ ] `New-ADObject -Type inetOrgPerson` with `userAccountControl = 514` in `-OtherAttributes` succeeds.
- [ ] Password set, change-at-logon, enable, group add, group remove, disable, and the final delete all succeed.
- [ ] `Get-ADUser -Identity <guid>` finds the inetOrgPerson (the worker addresses accounts by GUID).
- [ ] The inspection shows objectClass `top, person, organizationalPerson, user, inetOrgPerson`, objectCategory
      `CN=Person…`, `sAMAccountType 805306368`, an `S-1-5-21-…` SID and `pwdLastSet 0`.
- [ ] The test account is gone afterwards (`Get-ADUser -Filter "sAMAccountName -like 'genex.pf*'"` returns nothing).
- [ ] If any line fails, note the exact error and **do not continue**: the worker's cmdlet calls need adjusting first.

## 4. End to end through the web app

Install and start the worker (`Install-AdWorker.ps1`, then `Start-ScheduledTask`).

- [ ] Admin → AD workers: the worker shows **online** within a minute, with its host and version.
- [ ] *Send changes through the worker* is accepted (it is refused while no worker is online: also try that first).
- [ ] Complete **inetOrgPerson validation** for the domain (see [ad-validation](ad-validation/inetOrgPerson-validation.md)),
      including the manual checks: the new account can actually sign in and is forced to change its password.
- [ ] Full workflow with three different people/roles: Production uploads a row → SOC reviews → Production confirms →
      Approver approves → IT Admin provisions. The account appears in `WorkerTestGroup`'s OU, enabled, in the right
      groups, with the right UPN and GUID/SID/DN stored on the request.
- [ ] **Retry safety:** make provisioning fail after creation (e.g. temporarily deny group write), retry, and confirm no
      second account is created and the first is reconciled or rolled back.
- [ ] **Password reset** via a supervisor: the temporary password arrives by e-mail only; it is not in the audit log,
      the worker log (`worker.log`), the browser network responses or the database.
- [ ] Enable/disable, unlock and group add/remove from the user page all work.
- [ ] Worker **refusals** (each must fail with a clear message and change nothing): a sam without `genex.`, a 21-character
      sam, an OU outside `AllowedOuRoots`, `Domain Admins` as a group, a user with `adminCount=1`.
- [ ] Rotate the token: the old one stops working at once; the worker stops with an error until the new token is installed.
- [ ] Stop the worker: writes fail within a minute with "No AD worker is online…", nothing is queued for later.
- [ ] Kill the worker mid-job (during a create): the backend reports an unknown outcome or a timeout, and a retry
      reconciles rather than duplicating.
- [ ] Reboot the host: the scheduled task restarts the worker by itself.

## 5. Security events and alerts

- [ ] Add the worker account to **Event Log Readers** on each source DC; set `CollectEvents = $true` and `EventSources`.
- [ ] Alerts → Settings: collection on; recipients set. The preflight now shows `Can read the Security log` and parses
      sample events (read the printed target/actor/group/ip values and confirm they are sensible).
- [ ] Generate each event in the lab and find it on the Events tab with the **correct fields**:
      lock out a test account (bad passwords ×5, expect 4740 with the caller computer), a failed logon (4625 with
      source address), create/disable/delete a test account (4720/4725/4726), reset a password (4724 with actor),
      add and remove a test user from a group (4728/4729 or 4732/4733/4756/4757 with `MemberName`).
- [ ] Rules fire: 3 lockouts → alert; 10 failed logons → alert; one source against 8 accounts → password-spray alert;
      adding someone to a **privileged** group → high alert; an account created by someone not in *expected creators* →
      high alert; deleting an account → alert.
- [ ] Alerts are **not** raised for ordinary group changes or for the app's own worker account (add it to *expected creators*).
- [ ] Break the collector (remove Event Log Readers): a **Collector error** alert appears; fix it and the alert clears itself.
- [ ] Failed 4625 events: check `IpAddress` is real and not just the load balancer or VPN gateway.
- [ ] Note any event id/field that differs from what the code expects; fix `ConvertFrom-SecurityEventXml` and its test.

## 6. E-mail

- [ ] `SMTP_*` set; a test password reset sends a message to a test mailbox (TLS validated, no certificate override).
- [ ] An alert opens → exactly one mail per recipient, no repeat while it stays open; a resolved-then-recurring condition mails again.
- [ ] Take SMTP down briefly: nothing is lost; the mail goes out after it returns (up to 5 tries).

## 7. Before production

- [ ] Backups work: `deploy/backup.sh` and a restore into a scratch environment ([backup-restore.md](backup-restore.md)).
- [ ] [Security hardening checklist](security.md) completed, including `ALLOW_DIRECT_BULK_CREATE=false` and `SOD_ENFORCE=true`.
- [ ] `python -m app.seed --grant-default-permissions` reviewed (dry run) on the real database.
- [ ] The delegation list from section 1 is written down and approved by whoever owns AD.
- [ ] Production worker uses its own token, gMSA and config (never the lab's); `AllowInsecureHttp = $false`.
- [ ] Rollout plan: start with one low-risk OU, watch the audit log and Alerts for a week, then widen.

## Record of results

| Section | Date | Tester | Result | Notes / deviations |
|---|---|---|---|---|
| 1 Delegation | | | | |
| 2 Preflight | | | | |
| 3 AD calls | | | | |
| 4 End to end | | | | |
| 5 Events and alerts | | | | |
| 6 E-mail | | | | |
| 7 Production readiness | | | | |

Anything that fails here is a bug report for the worker or the docs: keep the exact error text (with names and
addresses redacted as your policy requires) and never include passwords or tokens.
