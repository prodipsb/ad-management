from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Protocol


class DirectoryError(Exception):
    """Any failure talking to the directory. Callers must fail closed on this."""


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


class Directory(Protocol):
    def test(self) -> str: ...
    def users_with_display_prefix(self, prefix: str) -> list[AdUser]: ...
    def sams_with_prefix(self, prefix: str) -> list[str]: ...
    def search_users(self, q: str, limit: int = 50) -> list[AdUser]: ...
    def get_user(self, guid: str) -> AdUser | None: ...
    def find_by_sam(self, sam: str) -> AdUser | None: ...
    def list_ous(self) -> list[dict]: ...
    def list_groups(self, q: str = "", limit: int = 50) -> list[dict]: ...
    def resolve_group(self, name_or_dn: str) -> str | None: ...
    def ou_exists(self, dn: str) -> bool: ...
    def cn_exists(self, ou_dn: str, cn: str) -> bool: ...
    def attr_exists(self, attr: str, value: str) -> bool: ...
    def create_user(self, u: NewUser) -> str: ...
    def set_enabled(self, guid: str, enabled: bool) -> None: ...
    def unlock(self, guid: str) -> None: ...
    def reset_password(self, guid: str, password: str, must_change: bool) -> None: ...
    def authenticate(self, sam: str, password: str) -> bool: ...
    def close(self) -> None: ...
