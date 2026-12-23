"""Seeds the lab domain so it looks like genexservices.com from the app's point of view.

* OUs:    Genex / Users / {Dhaka, Chattogram} / Dhaka / {Finance, IT}, Disabled Users, Groups, Service Accounts
* Groups: All Staff, Finance Team, IT Team, VPN Users, Dhaka Office, Chattogram Office
* svc-admgr: NOT a Domain Admin. It gets the same delegated rights as the production checklist:
    - OU=Users:  create/delete user AND inetOrgPerson objects + full control on user objects (incl. reset password)
    - OU=Groups: write the member attribute of group objects
* Test users reproducing AD-Login-Result.csv, plus a locked and a disabled user.
"""

import os
import time

import ldb
from samba.auth import system_session
from samba.dcerpc import security
from samba.ndr import ndr_unpack
from samba.param import LoadParm
from samba.samdb import SamDB
from samba.sd_utils import SDUtils

USER_CLASS = "bf967aba-0de6-11d0-a285-00aa003049e2"
INETORG_CLASS = "4828cc14-1437-45bc-9b07-ad6f015e5f28"  # accounts are created as inetOrgPerson
GROUP_CLASS = "bf967a9c-0de6-11d0-a285-00aa003049e2"
MEMBER_ATTR = "bf9679c0-0de6-11d0-a285-00aa003049e2"

lp = LoadParm()
lp.load_default()
db = SamDB(url=lp.samdb_url(), session_info=system_session(), lp=lp)
base = str(db.domain_dn())
realm = lp.get("realm").lower()
user_pw = os.environ["LAB_USER_PASSWORD"]


def dn(rel: str) -> str:
    return f"{rel},{base}"


def add_ou(rel: str) -> None:
    db.add({"dn": dn(rel), "objectClass": "organizationalUnit"})


OUS = [
    "OU=Genex",
    "OU=Users,OU=Genex",
    "OU=Dhaka,OU=Users,OU=Genex",
    "OU=Chattogram,OU=Users,OU=Genex",
    "OU=Finance,OU=Dhaka,OU=Users,OU=Genex",
    "OU=IT,OU=Dhaka,OU=Users,OU=Genex",
    "OU=Disabled Users,OU=Genex",
    "OU=Groups,OU=Genex",
    "OU=Service Accounts,OU=Genex",
]
for ou in OUS:
    add_ou(ou)

# --- service account with delegated rights only -------------------------------
db.newuser("svc-admgr", os.environ["LAB_SVC_PASSWORD"], userou="OU=Service Accounts,OU=Genex",
           givenname="AD Manager", surname="Service", description="AD User Manager service account (lab)")
db.setexpiry("(sAMAccountName=svc-admgr)", 0, no_expiry_req=True)
res = db.search(base, expression="(sAMAccountName=svc-admgr)", attrs=["objectSid"])
svc_sid = str(ndr_unpack(security.dom_sid, res[0]["objectSid"][0]))

sd = SDUtils(db)
users_ou = dn("OU=Users,OU=Genex")
sd.dacl_add_ace(users_ou, f"(OA;CI;CCDC;{USER_CLASS};;{svc_sid})")
sd.dacl_add_ace(users_ou, f"(OA;CIIO;GA;;{USER_CLASS};{svc_sid})")
# New accounts are created as inetOrgPerson (New-ADObject -Type inetOrgPerson), so the delegation must cover that class too.
sd.dacl_add_ace(users_ou, f"(OA;CI;CCDC;{INETORG_CLASS};;{svc_sid})")
sd.dacl_add_ace(users_ou, f"(OA;CIIO;GA;;{INETORG_CLASS};{svc_sid})")
sd.dacl_add_ace(dn("OU=Groups,OU=Genex"), f"(OA;CIIO;RPWP;{MEMBER_ATTR};{GROUP_CLASS};{svc_sid})")

# --- groups --------------------------------------------------------------------
GROUPS = ["All Staff", "Finance Team", "IT Team", "VPN Users", "Dhaka Office", "Chattogram Office"]
for g in GROUPS:
    db.newgroup(g, groupou="OU=Groups,OU=Genex")

# --- test users ----------------------------------------------------------------
OU_OF = {
    "Finance": "OU=Finance,OU=Dhaka,OU=Users,OU=Genex",
    "IT": "OU=IT,OU=Dhaka,OU=Users,OU=Genex",
    "Dhaka": "OU=Dhaka,OU=Users,OU=Genex",
    "Chattogram": "OU=Chattogram,OU=Users,OU=Genex",
    "Disabled Users": "OU=Disabled Users,OU=Genex",
}
USERS = [
    # display name, sam, first, last, ou, enabled, locked
    ("Papri Mondal", "genex.pmondal", "Papri", "Mondal", "Finance", True, False),
    ("Sharif Hossain", "genex.shossain", "Sharif", "Hossain", "IT", True, False),
    ("Md. Arif Hossian", "genex.mhossian", "Md. Arif", "Hossian", "Dhaka", True, False),
    ("Md. Arif Hossian1", "genex.mhossian1", "Md. Arif", "Hossian", "Chattogram", True, False),
    ("Md. Arif Hossian3", "genex.arifh3", "Md. Arif", "Hossian", "Dhaka", False, False),
    ("Rahim Uddin", "genex.rahimuddin", "Rahim", "Uddin", "Dhaka", True, True),
    ("Karim Ahmed", "genex.karimahmed", "Karim", "Ahmed", "Disabled Users", False, False),
]
for display, sam, first, last, ou, enabled, locked in USERS:
    user_dn = f"CN={display},{dn(OU_OF[ou])}"
    db.add({
        "dn": user_dn,
        "objectClass": "user",
        "sAMAccountName": sam,
        "displayName": display,
        "givenName": first,
        "sn": last,
        "userPrincipalName": f"{sam}@{realm}",
        "mail": f"{sam.split('.', 1)[-1]}@{realm}",
        "department": ou,
        "company": "Genex",
        "userAccountControl": "514",
    })
    db.setpassword(f"(sAMAccountName={sam})", user_pw, force_change_at_next_login=False)
    if enabled:
        db.enable_account(f"(sAMAccountName={sam})")
    else:
        db.disable_account(f"(sAMAccountName={sam})")
    db.add_remove_group_members("All Staff", [sam], add_members_operation=True)
    if locked:
        filetime = int((time.time() + 11644473600) * 10_000_000)
        m = ldb.Message(ldb.Dn(db, user_dn))
        m["lockoutTime"] = ldb.MessageElement(str(filetime), ldb.FLAG_MOD_REPLACE, "lockoutTime")
        try:
            db.modify(m)
        except ldb.LdbError as e:
            print(f"Note: could not mark {sam} as locked ({e}); lock it with wrong passwords instead.")

print(f"Seeded {len(OUS)} OUs, {len(GROUPS)} groups, svc-admgr and {len(USERS)} test users in {base}")
