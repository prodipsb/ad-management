# inetOrgPerson validation checklist

The existing environment creates accounts with `New-ADObject -Type inetOrgPerson` instead of `New-ADUser`.
This application keeps that method (`AdSettings.object_class = inetOrgPerson`) and **blocks account creation
in `ldap` mode until an operator has confirmed this checklist** (Admin > inetOrgPerson validation).
The built-in mock directory is never blocked.

## What the application does

1. Creates the object with objectClass `top, person, organizationalPerson, user, inetOrgPerson`, disabled (UAC 514).
2. Sets the password (`unicodePwd`), sets `pwdLastSet=0`, then enables the account (UAC 512), then adds groups.
3. If any step fails the half-created object is deleted again; if deleting fails the error says so.
4. Reads the object back and checks it (below). A failed check marks the request `failed`, keeps the GUID/DN,
   and a retry **reconciles** (re-verifies) instead of creating a second account.

## Automated checks (run by the server, both on "Inspect" and on "Confirm")

| Check | Why |
|---|---|
| objectClass contains `inetOrgPerson` and `user` | it is a security principal, not just a directory entry |
| objectCategory is `CN=Person,...` | `Get-ADUser` and most tools filter on it |
| `sAMAccountType` = 805306368 | a normal user account |
| `objectSid` present | it can be a member of groups and appear in ACLs |
| enabled | UAC bit 2 clear |
| `pwdLastSet` = 0 (new accounts only) | forces a password change at next sign-in |

## Manual checks (operator confirms; the server cannot observe them)

1. The account can sign in to the domain after the forced password change (workstation or `runas`).
2. `Set-ADAccountPassword` works on the object.
3. `Enable-ADAccount` / `Disable-ADAccount` work.
4. `Add-ADGroupMember` / removal work and `Get-ADPrincipalGroupMembership` lists the groups.
5. `pwdLastSet=0` forces the change at logon *in this domain* (policy can differ).

Reference commands (run by a person on a domain-joined host):

```powershell
Get-ADUser -Identity "<sam>" -Properties ObjectClass,ObjectCategory,SamAccountName,UserPrincipalName,Enabled,pwdLastSet,DistinguishedName | Format-List *
Get-ADObject -Identity "<dn>" -Properties objectClass,objectCategory,sAMAccountName,userPrincipalName,displayName,givenName,sn | Format-List *
Get-ADPrincipalGroupMembership "<sam>" | Select-Object Name,GroupScope,GroupCategory
```

## Service-account delegation (found during lab testing)

Delegated "create child" rights on a user OU are **per object class**. A service account delegated for `user`
only gets `insufficientAccessRights` when creating `inetOrgPerson`. Delegate both classes on the target OUs:

* Create/Delete child objects of class `user` **and** `inetOrgPerson` (GUID `4828cc14-1437-45bc-9b07-ad6f015e5f28`)
* Full control (or reset password, write userAccountControl/pwdLastSet/member) on descendant `user` and `inetOrgPerson` objects

## Evidence so far (lab Samba AD, NOT Microsoft AD)

Run against the dev stack's Samba domain `genexlab.local`: object created with the full class chain, `sAMAccountType`
805306368, SID assigned, `pwdLastSet=0` stored, and a bind with the temporary password was refused with
`data 773` (password must change) - which AD only returns after the credentials were accepted. This shows the
code path works; it does **not** replace the checklist on the real domain, because Samba differs from Microsoft AD
in details such as password policy and replication.

## Still open (need the real environment)

* Which domain(s) are production. The app is multi-domain and every domain has its own release gate, so run this checklist once per production domain (Admin → Domains, then switch to it).
* Whether production policy honours `pwdLastSet=0` exactly as in the lab.
* Whether `Get-ADUser` returns accounts created this way in the operator's tooling (manual check 1-4).
