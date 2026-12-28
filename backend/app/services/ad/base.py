import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Protocol

from app.services.ad.errors import friendly

log = logging.getLogger(__name__)


class DirectoryError(Exception):
    """Any failure talking to the directory. Callers must fail closed on this.

    str() is the readable message; `raw` is the original text for diagnosis.
    """

    def __init__(self, raw: str = ""):
        self.raw = str(raw)
        message = friendly(self.raw)
        if message != self.raw:
            log.warning("Directory error: %s", self.raw)
        super().__init__(message)


@dataclass
class AdUser:
    guid: str
    sam: str
    display_name: str
    dn: str
    given_name: str = ""
    sn: str = ""
    upn: str = ""
    mail: str = ""
    enabled: bool = True
    locked: bool = False
    department: str = ""
    title: str = ""
    office: str = ""
    phone: str = ""
    mobile: str = ""
    company: str = ""
    employee_id: str = ""
    description: str = ""
    when_created: datetime | None = None
    last_logon: datetime | None = None
    groups: list[str] = field(default_factory=list)

    @property
    def ou(self) -> str:
        return parent_dn(self.dn)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ou"] = self.ou
        return d


@dataclass
class NewUser:
    ou_dn: str
    cn: str
    sam: str
    upn: str
    display_name: str
    given_name: str
    sn: str
    password: str
    must_change_password: bool = True
    mail: str = ""
    department: str = ""
    title: str = ""
    office: str = ""
    phone: str = ""
    mobile: str = ""
    company: str = ""
    employee_id: str = ""
    description: str = ""
    group_dns: list[str] = field(default_factory=list)
    # The existing environment creates accounts as inetOrgPerson (New-ADObject -Type inetOrgPerson).
    object_class: str = "inetOrgPerson"


def parent_dn(dn: str) -> str:
    """DN of the container holding `dn` (handles escaped commas in the RDN)."""
    i = 0
    while i < len(dn):
        if dn[i] == "\\":
            i += 2
            continue
        if dn[i] == ",":
            return dn[i + 1 :]
        i += 1
    return ""


def dn_in_scope(dn: str, scopes: list[str] | None) -> bool:
    """None = unrestricted. A DN is in scope if it equals or sits below one of the scope OUs."""
    if scopes is None:
        return True
    d = dn.strip().lower()
    for s in scopes:
        s = s.strip().lower()
        if s and (d == s or d.endswith("," + s)):
            return True
    return False


# Membership of these groups is never changed through this application, wherever the groups live.
PRIVILEGED_GROUPS = ("domain admins", "enterprise admins", "schema admins", "administrators", "account operators",
                     "server operators", "backup operators", "print operators", "group policy creator owners",
                     "dnsadmins", "domain controllers", "read-only domain controllers", "cert publishers")


def group_cn(dn: str) -> str:
    first = dn.split(",", 1)[0]
    return first[3:] if first.lower().startswith("cn=") else first


def group_manageable(dn: str, groups_base: str) -> bool:
    """A group the app may change: below the configured groups OU and not an administrative group."""
    return dn_in_scope(dn, [groups_base]) and group_cn(dn).lower() not in PRIVILEGED_GROUPS


GROUP_NAME_BAD = set('\\/[]:;|=,+*?<>"@')
GROUP_SCOPES = ("global", "domainlocal", "universal")
GROUP_CATEGORIES = ("security", "distribution")


def check_group_name(name: str) -> str:
    """Returns the cleaned name or raises DirectoryError. Same rules for every directory type."""
    n = (name or "").strip()
    if not n or len(n) > 64:
        raise DirectoryError("A group name must be 1 to 64 characters.")
    if any(c in GROUP_NAME_BAD for c in n) or any(ord(c) < 32 for c in n) or n[0] in "# " or n.endswith("."):
        raise DirectoryError('A group name cannot contain \\ / [ ] : ; | = , + * ? < > " @ or start with #.')
    if n.lower() in PRIVILEGED_GROUPS:
        raise DirectoryError("That name belongs to an administrative group and cannot be used.")
    return n


class Directory(Protocol):
    def test(self) -> str: ...
    def users_with_display_prefix(self, prefix: str) -> list[AdUser]: ...
    def sams_with_prefix(self, prefix: str) -> list[str]: ...
    def search_users(self, q: str, limit: int = 50) -> list[AdUser]: ...
    def get_user(self, guid: str) -> AdUser | None: ...
    def find_by_sam(self, sam: str) -> AdUser | None: ...
    def inspect_user(self, sam: str) -> dict | None: ...
    def list_ous(self) -> list[dict]: ...
    def all_users(self) -> list[AdUser]: ...
    def manageable_group(self, dn: str) -> bool: ...
    def group_members(self, group_dn: str) -> list[AdUser]: ...
    def add_to_group(self, guid: str, group_dn: str) -> None: ...
    def remove_from_group(self, guid: str, group_dn: str) -> None: ...
    def create_group(self, name: str, description: str = "", scope: str = "global", category: str = "security") -> str: ...
    def update_group(self, group_dn: str, name: str | None = None, description: str | None = None) -> str: ...
    def delete_group(self, group_dn: str, force: bool = False) -> None: ...
    def group_info(self, group_dn: str) -> dict | None: ...
    def all_groups(self) -> list[dict]: ...
    def list_groups(self, q: str = "", limit: int = 50) -> list[dict]: ...
    def resolve_group(self, name_or_dn: str) -> str | None: ...
    def ou_exists(self, dn: str) -> bool: ...
    def cn_exists(self, ou_dn: str, cn: str) -> bool: ...
    def attr_exists(self, attr: str, value: str) -> bool: ...
    def create_user(self, u: NewUser) -> str: ...
    def update_user(self, guid: str, changes: dict[str, str]) -> None: ...
    def set_enabled(self, guid: str, enabled: bool) -> None: ...
    def unlock(self, guid: str) -> None: ...
    def reset_password(self, guid: str, password: str, must_change: bool) -> None: ...
    def authenticate(self, sam: str, password: str) -> bool: ...
    def close(self) -> None: ...


# AdUser fields an administrator may edit, mapped to their LDAP attribute. Login names, CN and OU are not editable.
EDITABLE_ATTRS = {
    "given_name": "givenName", "sn": "sn", "display_name": "displayName", "mail": "mail",
    "department": "department", "title": "title", "office": "physicalDeliveryOfficeName",
    "phone": "telephoneNumber", "mobile": "mobile", "company": "company", "employee_id": "employeeID",
    "description": "description",
}


# objectClass chains. AD derives inetOrgPerson from user, so it is a security principal as well.
OBJECT_CLASS_CHAIN = {
    "inetOrgPerson": ["top", "person", "organizationalPerson", "user", "inetOrgPerson"],
    "user": ["top", "person", "organizationalPerson", "user"],
}
SAM_ACCOUNT_TYPE_USER = 805306368  # SAM_NORMAL_USER_ACCOUNT


def validate_inspection(info: dict | None, expect_class: str = "inetOrgPerson", expect_must_change: bool = True) -> list[dict]:
    """Checks one directory object against what a working enabled user principal looks like.

    Returns a list of {"check", "ok", "detail"}. Pure function so the same logic serves the
    post-creation verification and the manual validation checklist for existing accounts.
    """
    if not info:
        return [{"check": "object found", "ok": False, "detail": "No such account."}]
    classes = {c.lower() for c in info.get("object_classes", [])}
    cat = (info.get("object_category") or "").lower()
    checks = [
        ("object found", True, info.get("dn", "")),
        (f"objectClass contains {expect_class}", expect_class.lower() in classes, ", ".join(info.get("object_classes", []))),
        ("objectClass contains user (security principal)", "user" in classes, ""),
        ("objectCategory is Person", cat.startswith("cn=person,"), info.get("object_category", "")),
        ("sAMAccountType is a normal user account", info.get("sam_account_type") == SAM_ACCOUNT_TYPE_USER,
         str(info.get("sam_account_type"))),
        ("objectSid present", bool(info.get("sid")), info.get("sid", "")),
        ("account enabled", bool(info.get("enabled")), ""),
    ]
    if expect_must_change:
        checks.append(("pwdLastSet = 0 (change at next logon)", info.get("pwd_last_set") == 0, str(info.get("pwd_last_set"))))
    return [{"check": c, "ok": bool(ok), "detail": d} for c, ok, d in checks]
