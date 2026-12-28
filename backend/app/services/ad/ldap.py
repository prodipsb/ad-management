"""Real Active Directory over LDAPS using ldap3."""

import os
import ssl
import uuid
from datetime import datetime, timedelta

from ldap3 import (
    BASE,
    FIRST,
    LEVEL,
    MODIFY_ADD,
    MODIFY_DELETE,
    MODIFY_REPLACE,
    NONE,
    SUBTREE,
    Connection,
    Server,
    ServerPool,
    Tls,
)
from ldap3.core.exceptions import (
    LDAPException,
    LDAPNoSuchObjectResult,
    LDAPSizeLimitExceededResult,
)
from ldap3.utils.conv import escape_bytes, escape_filter_chars
from ldap3.utils.dn import escape_rdn

from app.services.ad.base import (
    OBJECT_CLASS_CHAIN,
    AdUser,
    DirectoryError,
    GROUP_CATEGORIES,
    GROUP_SCOPES,
    NewUser,
    check_group_name,
    dn_in_scope,
    group_cn,
    group_manageable,
    EDITABLE_ATTRS,
)

USER_ATTRS = [
    "objectGUID",
    "sAMAccountName",
    "displayName",
    "givenName",
    "sn",
    "userPrincipalName",
    "mail",
    "userAccountControl",
    "lockoutTime",
    "department",
    "title",
    "physicalDeliveryOfficeName",
    "telephoneNumber",
    "mobile",
    "company",
    "employeeID",
    "description",
    "whenCreated",
    "lastLogonTimestamp",
    "memberOf",
]

UAC_DISABLED = 0x2
UAC_NORMAL = 512
UAC_NORMAL_DISABLED = 514

ALLOWED_EXISTS_ATTRS = {"userPrincipalName", "mail", "sAMAccountName", "displayName", "employeeID"}


def _bad_class(name: str):
    raise DirectoryError(f"Unsupported object class '{name}'.")


def _sid(raw: bytes) -> str:
    if len(raw) < 8:
        return ""
    count = raw[1]
    auth = int.from_bytes(raw[2:8], "big")
    subs = [int.from_bytes(raw[8 + 4 * i : 12 + 4 * i], "little") for i in range(count)]
    return "S-%d-%d%s" % (raw[0], auth, "".join(f"-{x}" for x in subs))


def _esc(value: str) -> str:
    return escape_filter_chars(value)


def _raw_map(entry: dict) -> dict:
    return {k.lower(): v for k, v in (entry.get("raw_attributes") or {}).items()}


def _str(raw: dict, name: str) -> str:
    vals = raw.get(name.lower()) or []
    if not vals:
        return ""
    v = vals[0]
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)


def _int(raw: dict, name: str) -> int:
    try:
        return int(_str(raw, name) or 0)
    except ValueError:
        return 0


def _gen_time(value: str) -> datetime | None:
    try:
        return datetime.strptime(value[:14], "%Y%m%d%H%M%S") if value else None
    except ValueError:
        return None


def _filetime(value: int) -> datetime | None:
    if value <= 0:
        return None
    return datetime(1601, 1, 1) + timedelta(microseconds=value // 10)


class LdapDirectory:
    def __init__(self, s, bind_password: str, ca_file: str):
        hosts = [h.strip() for h in (s.hosts or "").split(",") if h.strip()]
        if not hosts:
            raise DirectoryError("No domain controller configured (Admin → Settings).")
        tls = None
        if s.use_ssl:
            tls = Tls(
                validate=ssl.CERT_REQUIRED if s.verify_cert else ssl.CERT_NONE,
                ca_certs_file=ca_file if (s.verify_cert and ca_file and os.path.exists(ca_file)) else None,
            )
        servers = [
            Server(h, port=s.port, use_ssl=s.use_ssl, tls=tls, get_info=NONE, connect_timeout=5) for h in hosts
        ]
        self.pool = ServerPool(servers, FIRST, active=1, exhaust=True)
        self.base_dn = s.base_dn
        # Groups the app may list and assign; keeps built-in groups such as Domain Admins out of reach.
        self.groups_base = (getattr(s, "groups_ou", "") or "").strip() or s.base_dn
        try:
            self.conn = Connection(
                self.pool,
                user=s.bind_dn,
                password=bind_password,
                auto_bind=True,
                raise_exceptions=True,
                receive_timeout=20,
                auto_referrals=False,
            )
        except LDAPException as e:
            raise DirectoryError(f"Cannot connect or bind to AD: {e}") from e

    def close(self) -> None:
        try:
            self.conn.unbind()
        except Exception:
            pass

    # ------------------------------------------------------------------
    def _search(self, base: str, flt: str, attrs: list[str], scope=SUBTREE, size_limit: int = 0) -> list[dict]:
        try:
            if size_limit:
                try:
                    self.conn.search(base, flt, scope, attributes=attrs, size_limit=size_limit)
                except LDAPSizeLimitExceededResult:
                    pass
                entries = self.conn.response or []
            else:
                entries = self.conn.extend.standard.paged_search(
                    base, flt, scope, attributes=attrs, paged_size=500, generator=False
                )
        except LDAPNoSuchObjectResult:
            return []
        except LDAPException as e:
            raise DirectoryError(f"AD search failed: {e}") from e
        return [e for e in entries if e.get("type") == "searchResEntry"]

    def _to_user(self, entry: dict) -> AdUser:
        raw = _raw_map(entry)
        guid_raw = (raw.get("objectguid") or [b""])[0]
        uac = _int(raw, "userAccountControl")
        return AdUser(
            guid=str(uuid.UUID(bytes_le=guid_raw)) if len(guid_raw) == 16 else "",
            sam=_str(raw, "sAMAccountName"),
            display_name=_str(raw, "displayName"),
            dn=entry.get("dn", ""),
            given_name=_str(raw, "givenName"),
            sn=_str(raw, "sn"),
            upn=_str(raw, "userPrincipalName"),
            mail=_str(raw, "mail"),
            enabled=not (uac & UAC_DISABLED),
            locked=_int(raw, "lockoutTime") > 0,
            department=_str(raw, "department"),
            title=_str(raw, "title"),
            office=_str(raw, "physicalDeliveryOfficeName"),
            phone=_str(raw, "telephoneNumber"),
            mobile=_str(raw, "mobile"),
            company=_str(raw, "company"),
            employee_id=_str(raw, "employeeID"),
            description=_str(raw, "description"),
            when_created=_gen_time(_str(raw, "whenCreated")),
            last_logon=_filetime(_int(raw, "lastLogonTimestamp")),
            groups=[v.decode("utf-8", "replace") for v in raw.get("memberof", [])],
        )

    def _user_dn(self, guid: str) -> tuple[str, int]:
        try:
            guid_bytes = uuid.UUID(guid).bytes_le
        except ValueError as e:
            raise DirectoryError("Invalid user id.") from e
        res = self._search(self.base_dn, f"(objectGUID={escape_bytes(guid_bytes)})", ["userAccountControl"], size_limit=1)
        if not res:
            raise DirectoryError("User not found.")
        return res[0]["dn"], _int(_raw_map(res[0]), "userAccountControl")

    # ------------------------------------------------------------------
    def test(self) -> str:
        # The bind in __init__ already proved the credentials. "Who am I" is optional (Samba lacks it).
        try:
            who = self.conn.extend.standard.who_am_i() or self.conn.user
        except LDAPException:
            who = self.conn.user
        if not self.ou_exists(self.base_dn, any_class=True):
            raise DirectoryError(f"Connected as {who}, but base DN not found: {self.base_dn}")
        server = self.conn.server.host if self.conn.server else "?"
        return f"Connected to {server} as {who}. Base DN found."

    def users_with_display_prefix(self, prefix: str) -> list[AdUser]:
        flt = f"(&(objectCategory=person)(objectClass=user)(displayName={_esc(prefix)}*))"
        return [self._to_user(e) for e in self._search(self.base_dn, flt, USER_ATTRS)]

    def sams_with_prefix(self, prefix: str) -> list[str]:
        # sAMAccountName is unique across users, groups and computers, so check every object.
        res = self._search(self.base_dn, f"(sAMAccountName={_esc(prefix)}*)", ["sAMAccountName"])
        return [_str(_raw_map(e), "sAMAccountName") for e in res]

    def search_users(self, q: str, limit: int = 50) -> list[AdUser]:
        e = _esc(q)
        flt = (
            "(&(objectCategory=person)(objectClass=user)"
            f"(|(displayName=*{e}*)(sAMAccountName=*{e}*)(mail=*{e}*)(employeeID={e})))"
        )
        return [self._to_user(x) for x in self._search(self.base_dn, flt, USER_ATTRS, size_limit=limit)]

    def get_user(self, guid: str) -> AdUser | None:
        try:
            guid_bytes = uuid.UUID(guid).bytes_le
        except ValueError:
            return None
        res = self._search(self.base_dn, f"(objectGUID={escape_bytes(guid_bytes)})", USER_ATTRS, size_limit=1)
        return self._to_user(res[0]) if res else None

    def find_by_sam(self, sam: str) -> AdUser | None:
        flt = f"(&(objectCategory=person)(objectClass=user)(sAMAccountName={_esc(sam)}))"
        res = self._search(self.base_dn, flt, USER_ATTRS, size_limit=1)
        return self._to_user(res[0]) if res else None

    def inspect_user(self, sam: str) -> dict | None:
        """Raw facts about an account, used to verify creation and to validate existing accounts."""
        attrs = ["objectClass", "objectCategory", "sAMAccountType", "userAccountControl", "pwdLastSet",
                 "objectSid", "objectGUID", "userPrincipalName", "memberOf", "distinguishedName"]
        res = self._search(self.base_dn, f"(&(objectClass=user)(sAMAccountName={_esc(sam)}))", attrs, size_limit=1)
        if not res:
            return None
        raw = _raw_map(res[0])
        guid_raw = (raw.get("objectguid") or [b""])[0]
        sid_raw = (raw.get("objectsid") or [b""])[0]
        uac = _int(raw, "userAccountControl")
        return {
            "dn": res[0]["dn"],
            "guid": str(uuid.UUID(bytes_le=guid_raw)) if len(guid_raw) == 16 else "",
            "sid": _sid(sid_raw),
            "object_classes": [v.decode("utf-8", "replace") for v in raw.get("objectclass", [])],
            "object_category": _str(raw, "objectCategory"),
            "sam_account_type": _int(raw, "sAMAccountType"),
            "enabled": not (uac & UAC_DISABLED),
            "pwd_last_set": _int(raw, "pwdLastSet"),
            "upn": _str(raw, "userPrincipalName"),
            "groups": [v.decode("utf-8", "replace") for v in raw.get("memberof", [])],
        }

    def list_ous(self) -> list[dict]:
        res = self._search(self.base_dn, "(objectClass=organizationalUnit)", ["ou"])
        ous = [{"name": _str(_raw_map(e), "ou"), "dn": e["dn"]} for e in res]
        return sorted(ous, key=lambda o: list(reversed(o["dn"].lower().split(","))))

    def all_users(self) -> list[AdUser]:
        """Every user principal under the base DN (paged), for synchronisation."""
        return [self._to_user(e) for e in self._search(
            self.base_dn, "(&(objectCategory=person)(objectClass=user))", USER_ATTRS)]

    def all_groups(self) -> list[dict]:
        res = self._search(self.groups_base, "(objectClass=group)", ["cn"])
        return sorted(({"name": _str(_raw_map(e), "cn"), "dn": e["dn"]} for e in res), key=lambda g: g["name"].lower())

    def manageable_group(self, dn: str) -> bool:
        return group_manageable(dn, self.groups_base)

    def group_members(self, group_dn: str) -> list[AdUser]:
        """Direct members that are user accounts (nested groups are not expanded)."""
        flt = f"(&(objectCategory=person)(objectClass=user)(memberOf={escape_filter_chars(group_dn)}))"
        return [self._to_user(e) for e in self._search(self.base_dn, flt, USER_ATTRS, size_limit=2000)]

    def _change_member(self, guid: str, group_dn: str, op) -> None:
        if not self.manageable_group(group_dn):
            raise DirectoryError("This group cannot be changed from here (outside the groups OU, or administrative).")
        user_dn, _ = self._user_dn(guid)
        try:
            self.conn.modify(group_dn, {"member": [(op, [user_dn])]})
        except LDAPException as e:
            raise DirectoryError(f"Group change failed: {e}") from e

    def add_to_group(self, guid: str, group_dn: str) -> None:
        self._change_member(guid, group_dn, MODIFY_ADD)

    def remove_from_group(self, guid: str, group_dn: str) -> None:
        self._change_member(guid, group_dn, MODIFY_DELETE)

    def _gentry(self, e: dict) -> dict:
        raw = _raw_map(e)
        gt = 0
        try:
            gt = int(_str(raw, "groupType") or 0)
        except ValueError:
            pass
        scope = "global" if gt & 2 else "domainlocal" if gt & 4 else "universal" if gt & 8 else "global"
        members = raw.get("member") or []
        return {"name": _str(raw, "cn"), "dn": e["dn"], "description": _str(raw, "description"), "scope": scope,
                "category": "security" if gt & -2147483648 else "distribution", "member_count": len(members)}

    def list_groups(self, q: str = "", limit: int = 50) -> list[dict]:
        flt = f"(&(objectClass=group)(cn=*{_esc(q)}*))" if q else "(objectClass=group)"
        res = self._search(self.groups_base, flt, ["cn", "description", "groupType", "member"], size_limit=limit)
        return sorted((self._gentry(e) for e in res), key=lambda g: g["name"].lower())

    def group_info(self, group_dn: str) -> dict | None:
        if not dn_in_scope(group_dn, [self.groups_base]):
            return None
        res = self._search(group_dn, "(objectClass=group)", ["cn", "description", "groupType", "member"],
                           scope=BASE, size_limit=1)
        return self._gentry(res[0]) if res else None

    def create_group(self, name: str, description: str = "", scope: str = "global", category: str = "security") -> str:
        name = check_group_name(name)
        if scope not in GROUP_SCOPES or category not in GROUP_CATEGORIES:
            raise DirectoryError("Unknown group scope or category.")
        if self.groups_base.lower() == self.base_dn.lower():
            raise DirectoryError("Set a groups OU for this domain (Admin > Domains) before creating groups.")
        bit = {"global": 2, "domainlocal": 4, "universal": 8}[scope]
        gtype = bit | (-2147483648 if category == "security" else 0)
        dn = f"CN={escape_rdn(name)},{self.groups_base}"
        attrs = {"sAMAccountName": name, "groupType": gtype}
        if description:
            attrs["description"] = description[:1024]
        try:
            self.conn.add(dn, object_class=["top", "group"], attributes=attrs)
        except LDAPException as e:
            raise DirectoryError(f"Group creation failed: {e}") from e
        return dn

    def update_group(self, group_dn: str, name: str | None = None, description: str | None = None) -> str:
        if not self.manageable_group(group_dn):
            raise DirectoryError("This group cannot be changed from here (outside the groups OU, or administrative).")
        dn = group_dn
        try:
            if description is not None:
                change = [(MODIFY_REPLACE, [description[:1024]])] if description else [(MODIFY_REPLACE, [])]
                self.conn.modify(dn, {"description": change})
            if name is not None and name.strip() != group_cn(dn):
                name = check_group_name(name)
                self.conn.modify_dn(dn, f"CN={escape_rdn(name)}")
                dn = f"CN={escape_rdn(name)},{dn.split(',', 1)[1]}"
                self.conn.modify(dn, {"sAMAccountName": [(MODIFY_REPLACE, [name])]})
        except LDAPException as e:
            raise DirectoryError(f"Group update failed: {e}") from e
        return dn

    def delete_group(self, group_dn: str, force: bool = False) -> None:
        if not self.manageable_group(group_dn):
            raise DirectoryError("This group cannot be deleted from here (outside the groups OU, or administrative).")
        try:
            self.conn.delete(group_dn)
        except LDAPException as e:
            raise DirectoryError(f"Group deletion failed: {e}") from e

    def resolve_group(self, name_or_dn: str) -> str | None:
        v = name_or_dn.strip()
        if not v:
            return None
        if "=" in v and "," in v:
            if not dn_in_scope(v, [self.groups_base]):
                return None
            res = self._search(v, "(objectClass=group)", ["cn"], scope=BASE, size_limit=1)
        else:
            e = _esc(v)
            res = self._search(
                self.groups_base, f"(&(objectClass=group)(|(cn={e})(sAMAccountName={e})))", ["cn"], size_limit=1
            )
        return res[0]["dn"] if res else None

    def ou_exists(self, dn: str, any_class: bool = False) -> bool:
        flt = "(objectClass=*)" if any_class else "(|(objectClass=organizationalUnit)(objectClass=container))"
        return bool(self._search(dn, flt, ["objectClass"], scope=BASE, size_limit=1))

    def cn_exists(self, ou_dn: str, cn: str) -> bool:
        return bool(self._search(ou_dn, f"(cn={_esc(cn)})", ["cn"], scope=LEVEL, size_limit=1))

    def attr_exists(self, attr: str, value: str) -> bool:
        if attr not in ALLOWED_EXISTS_ATTRS:
            raise DirectoryError(f"Unsupported attribute {attr}")
        if not value:
            return False
        return bool(self._search(self.base_dn, f"({attr}={_esc(value)})", ["cn"], size_limit=1))

    def create_user(self, u: NewUser) -> str:
        dn = f"CN={escape_rdn(u.cn)},{u.ou_dn}"
        attrs = {
            "objectClass": OBJECT_CLASS_CHAIN.get(u.object_class) or _bad_class(u.object_class),
            "cn": u.cn,
            "sAMAccountName": u.sam,
            "userPrincipalName": u.upn,
            "displayName": u.display_name,
            "givenName": u.given_name,
            "sn": u.sn,
            "userAccountControl": UAC_NORMAL_DISABLED,
        }
        optional = {
            "mail": u.mail,
            "department": u.department,
            "title": u.title,
            "physicalDeliveryOfficeName": u.office,
            "telephoneNumber": u.phone,
            "mobile": u.mobile,
            "company": u.company,
            "employeeID": u.employee_id,
            "description": u.description,
        }
        attrs.update({k: v for k, v in optional.items() if v})

        try:
            self.conn.add(dn, attributes=attrs)
        except LDAPException as e:
            raise DirectoryError(f"Create failed: {e}") from e

        step = "set password"
        try:
            if not self.conn.extend.microsoft.modify_password(dn, u.password):
                raise DirectoryError("password rejected (check domain password policy)")
            if u.must_change_password:
                step = "force password change"
                self.conn.modify(dn, {"pwdLastSet": [(MODIFY_REPLACE, [0])]})
            step = "enable account"
            self.conn.modify(dn, {"userAccountControl": [(MODIFY_REPLACE, [UAC_NORMAL])]})
            for g in u.group_dns:
                step = f"add to group {g}"
                self.conn.modify(g, {"member": [(MODIFY_ADD, [dn])]})
        except Exception as e:
            try:
                self.conn.delete(dn)
                rolled = "the account was removed again"
            except Exception:
                rolled = "ROLLBACK FAILED, remove the account manually"
            raise DirectoryError(f"Failed at step '{step}': {e}. {rolled}.") from e
        return dn

    def update_user(self, guid: str, changes: dict[str, str]) -> None:
        dn, _ = self._user_dn(guid)
        mods = {EDITABLE_ATTRS[k]: [(MODIFY_REPLACE, [v] if v else [])] for k, v in changes.items()}
        try:
            self.conn.modify(dn, mods)  # one request, so AD applies all of it or none
        except LDAPException as e:
            raise DirectoryError(str(e)) from e

    def set_enabled(self, guid: str, enabled: bool) -> None:
        dn, uac = self._user_dn(guid)
        new = (uac & ~UAC_DISABLED) if enabled else (uac | UAC_DISABLED)
        try:
            self.conn.modify(dn, {"userAccountControl": [(MODIFY_REPLACE, [new])]})
        except LDAPException as e:
            raise DirectoryError(str(e)) from e

    def unlock(self, guid: str) -> None:
        dn, _ = self._user_dn(guid)
        try:
            self.conn.modify(dn, {"lockoutTime": [(MODIFY_REPLACE, [0])]})
        except LDAPException as e:
            raise DirectoryError(str(e)) from e

    def reset_password(self, guid: str, password: str, must_change: bool) -> None:
        dn, _ = self._user_dn(guid)
        try:
            if not self.conn.extend.microsoft.modify_password(dn, password):
                raise DirectoryError("Password rejected (check domain password policy).")
            if must_change:
                self.conn.modify(dn, {"pwdLastSet": [(MODIFY_REPLACE, [0])]})
            self.conn.modify(dn, {"lockoutTime": [(MODIFY_REPLACE, [0])]})
        except LDAPException as e:
            raise DirectoryError(str(e)) from e

    def authenticate(self, sam: str, password: str) -> bool:
        if not password:  # an empty password would be an anonymous bind that "succeeds"
            return False
        user = self.find_by_sam(sam)
        if not user or not user.enabled:
            return False
        c = Connection(self.pool, user=user.dn, password=password, raise_exceptions=False, auto_referrals=False)
        try:
            return bool(c.bind())
        except LDAPException:
            return False
        finally:
            try:
                c.unbind()
            except Exception:
                pass
