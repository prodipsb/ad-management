# Windows security events and alerts

The worker ([worker.md](worker.md)) can read a fixed set of events from the domain controllers' Security logs and
send them to the backend, which evaluates alert rules and e-mails new alerts. Everything is **off by default** and
per domain.

## What is collected

Only these event ids, hard-coded in the worker and checked again by the backend (anything else is rejected):

| Ids | Meaning |
|---|---|
| 4625 | failed logon (account, source address/workstation, status) |
| 4740, 4767 | account locked out (with the caller computer) / unlocked |
| 4720, 4722, 4725, 4726, 4738 | account created / enabled / disabled / deleted / changed |
| 4723, 4724 | password change attempt / password reset (account and actor) |
| 4728, 4729, 4732, 4733, 4756, 4757 | member added to / removed from a global, local or universal group |

Successful logons (4624) are deliberately not collected: the volume is large and none of the rules need them.
Events about computer accounts (`NAME$`) are dropped. Only the normalised fields (actor, target, group, member DN,
source address, workstation, a short detail string) are copied; nothing else from the event leaves the DC.
Retention is 90 days.

## Rules

| Rule | Default | Severity |
|---|---|---|
| Repeated account lockouts | 3 lockouts of one account in 60 min | medium |
| Many failed logons for one account | 10 in 10 min | medium |
| One source failing against many accounts (password spray) | 8 accounts in 10 min | high |
| Member added to a privileged group | any (Domain/Enterprise/Schema Admins, Administrators, operators, …) | high |
| Account deleted | any | medium |
| Account created by an unexpected actor | any creator not in the *expected creators* list (rule is off while the list is empty) | high |
| Many password resets by one actor | 10 in 10 min | medium |
| Collector not reporting / collector error | worker online but no report for 15 min, or it reports a read error | medium |

Thresholds, windows and on/off are editable per domain (Alerts → Settings) and validated by the server. A repeat of an
open or acknowledged alert refreshes it instead of opening another; once resolved, the same condition opens a new one.
Collector alerts resolve themselves when the problem clears. The Monitoring page shows a finding while alerts are open.

## Notification

High and medium alerts are e-mailed **once**, when they open, to the domain's recipient list, using the same SMTP
settings as password reset (`SMTP_*` in `.env`). The worker container's minute tick sends them, so an SMTP outage only
delays mail: sending is retried up to 5 times. Alerts older than 24 h are never mailed (adding recipients later does
not send a backlog). There is no webhook/SIEM output yet.

## Set-up

1. Worker config: `CollectEvents = $true` and `EventSources = @('dc01…','dc02…')` (empty = the machine it runs on).
2. The worker's service account must read the Security log of each source: add it to **Event Log Readers** on
   those DCs (remote reads also need the Remote Event Log Management firewall rules).
3. Alerts page → Settings: tick *Collect Windows security events*, add recipients, and (optional) the accounts that
   are allowed to create users, e.g. the worker's own service account.

The backend keeps the bookmark (highest stored record id per source DC), so the worker holds no state and a
reinstalled worker resumes where it left off. With no bookmark it starts 15 minutes back. A DC whose log wrapped past
the bookmark loses what was overwritten. A read failure (for example, access denied) is reported to the backend,
which raises a *Collector error* alert rather than failing silently.

Permissions: `alert.view` (view alerts/events) and `alert.manage` (acknowledge/resolve, settings). New installs give
view to IT Admin, SOC and Auditor, and manage to SOC; existing roles are not changed, so grant them under Admin → Roles.

## Limits

* Verified with a stubbed `Get-WinEvent` and sample event XML, not a real DC (the lab checklist is [lab-validation.md](lab-validation.md)). Field names follow Microsoft's documented
  event schemas, but check the Events tab against a real DC before relying on a rule (especially 4740's caller
  computer, 4625 status codes and the group events' `MemberName`).
* Only the Security log of AD domain controllers is covered; there is no endpoint, VPN or Exchange telemetry.
* Source-address based rules depend on the DC recording a usable `IpAddress` (NAT/proxies can hide the real source).
* Alert e-mail delivery was tested with a mocked mailer only.
* Application-level events (web logins, resets) stay in the audit log and are not turned into alerts.
