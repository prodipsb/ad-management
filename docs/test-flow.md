# Test the full flow yourself (dev stack, lab domain)

Everything here runs against the **lab** domain `genexlab.local` (Samba AD in Docker). Nothing touches production.
Open the app at `http://localhost:8080`. Data file: [`docs/sample-data/requests-50.csv`](sample-data/requests-50.csv).

## What is already prepared

* Lab OUs: `OU=Genex` → `Users` → `Dhaka` (→ `Finance`, `IT`) and `Chattogram`; `Groups`; `Disabled Users`.
* **No groups.** The lab ships without any; you create the ones you want on the **Groups** page (below).
* A **reference inetOrgPerson account `genex.refinet`** (created in the lab for step 2; it passes every automated check).
* 50 sample employees in the CSV (below).

## Step 1: create the people (two Admins, so separation of duties works)

Sign in as **admin**, open **Admin → App users → New user** and create these. Use passwords you choose; do not reuse a
real one. Tick the domain *Default* for every user and set a valid e-mail (any `@example.test` is fine).

| Username | Role | Does |
|---|---|---|
| `admin2` | Admin | approves |
| `soc.user` | SOC | reviews / edits names |
| `sup.dhaka`, `sup.ctg`, `sup.finance`, `sup.it` | Supervisor | the CSV names these as supervisors |

The same person cannot do two steps on one request (`SOD_ENFORCE=true`): that is why there are separate users.

## Step 1b: create your own groups (optional, as admin)

**Groups → Create group** (needs `ad.group.admin`, which Admin has). Give a name, optional description, scope and type
(Global security is the usual choice). Use **Edit** to rename or change the description, **Delete** to remove it
(a group that still has members asks for a second confirmation showing the count). The app refuses names of
administrative groups, groups outside the domain's Groups OU, and renaming or deleting a group that an open request or a
template still lists. To put people in a group afterwards: open a user's profile (Find users, or a member row on the Groups page) and add the group there. The CSV's `Groups` column is empty; fill it with the names of groups you created if you want
provisioning to add people to them.

## Step 2: release production writes for the lab domain (as admin)

Provisioning stays blocked until this is done.

1. **Admin → inetOrgPerson validation → Inspect** `genex.refinet`. Every check should be green (class
   `inetOrgPerson`, category Person, type 805306368, SID present, enabled).
2. Tick the five manual checks and **Confirm and release production writes**. The server cannot observe those five;
   in the lab you are attesting them. Verify them for real on the first account you provision (Step 7).

## Step 3: upload the 50 rows (as `admin`)

1. **Requests → Upload CSV / Excel** → choose `docs/sample-data/requests-50.csv`.
2. Expected result (checked beforehand with a dry run against the lab): **48 created, 2 rejected**.

| File line | Person | Expected |
|---|---|---|
| 2 to 45 | 44 ordinary employees (Finance, IT, Dhaka, Chattogram) | created |
| 46 | Md. Arif Hossian | created as **Md. Arif Hossian2** (`genex.mhossian2`): the name exists in the lab, so a number is added |
| 47 | Rahim Uddin | created as **Rahim Uddin1** (`genex.rahimuddin1`) |
| 48 | duplicate of line 2 | **rejected**: duplicate of an earlier row |
| 49 | Tahmina (no last name) | **rejected**: name empty |
| 50 | Mohammad Abdullah-Al-Mamunur-Rashid | created; login is cut to the 20-character limit (`genex.mabdullahalm`) |

3. Open a request: you see the suggested name, login, UPN, OU, groups and a version number (v1).

## Step 4: SOC review (as `soc.user`)

1. **Requests**, status filter *SOC review*. Open one. **Check availability** re-checks the name against AD;
   **Edit (new version)** changes something (e.g. the display name) and creates **v2**; v1 stays readable (versions are immutable).
2. Press **Send for confirmation** on the requests you want to move on (do this for most of the 48).
3. Try the same button as `admin`: it must not be offered or must be refused.

## Step 5: confirm and approve

1. `admin`: open a request *Awaiting confirmation* → **Confirm v1** (or v2). The confirmation is bound to that exact
   version. Try **Return to SOC** on one, then fix and resend it as `soc.user`.
2. `admin2`: open a request *Awaiting approval* → **Approve v…**. Use **Reject…** (with a reason) on one request.
3. Edit an already confirmed request as `soc.user` (new version): the earlier confirmation no longer applies and it goes back.

## Step 6: provision (as `admin`)

1. Open an *Approved* request → **Provision in AD**. It re-checks the name, OU and groups first. The result stores GUID, SID, DN.
2. Optional: put a group name that does not exist in a request's *Groups* field (edit → new version → confirm → approve) and provision it: expect a clear failure that names the group, and no account created.
3. A *Failed* request offers **Retry provisioning**; fix what failed (edit groups → new version → confirm → approve), retry: no duplicate account.
4. For many, repeat on each approved request; they are independent. After provisioning, **Show initial password (once)** reveals the temporary password a single time.

## Step 7: check the result in AD and verify the manual checks

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml exec samba-ad \
  ldbsearch -H /var/lib/samba/private/sam.ldb -b "DC=genexlab,DC=local" "(sAMAccountName=genex.nusratjahan)" objectClass memberOf userAccountControl pwdLastSet
```

* `objectClass` lists `inetOrgPerson`; `memberOf` shows the groups; `pwdLastSet: 0` means "must change at next logon".
* The temporary password appears **once** on the request page (**Show initial password**). To test sign-in:
  `docker compose … exec samba-ad smbclient -L localhost -U genex.nusratjahan` and enter it (expect a password-must-change
  message in the lab; that is the forced change working).

## Step 7b: supervisors and password reset

1. **Supervisors** (as `admin`): map a few new employees to `sup.dhaka` etc. History is kept when you change one.
2. **Password reset** needs e-mail. The dev stack has no SMTP, so a reset reports that e-mail is not configured. Set
   `SMTP_*` in `.env` (a local mail catcher such as Mailpit works) and `docker compose up -d backend worker`, then sign in as
   `sup.dhaka` → **Password reset** → one of their employees. The password goes only to the e-mail.

## Step 8: see the data everywhere

* **Directory sync → Run now** (admin): the new users appear; run again: "no changes".
* **Find users**, **Groups** (members per group), **Monitoring**, **Reports** (export CSV/XLSX/PDF), **Audit log**
  (filter by domain and action `request.`), **Alerts** (empty unless events are collected).

## Start over / clean up

Requests and audit entries stay (history is by design). To remove the lab accounts, delete them in the lab only, e.g.
`samba-tool user delete genex.nusratjahan` inside the `samba-ad` container, then run **Directory sync** (they show as removed).
Never run such deletes against anything but this lab.

## About groups and the sample OUs

The requirement never names any group, so none are pre-loaded. The OU layout (Genex / Users / Dhaka / …) is lab sample data.
Your real groups come from your AD; the app reads and manages them below the domain's *Groups OU* setting.
