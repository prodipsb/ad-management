"""Built-in test directory stored in MariaDB (AD mode = mock).

Lets the whole application be used and tested without a domain controller.
Behaves like AD for everything this app does: case-insensitive matching, unique sAMAccountName,
CN unique within an OU.
"""

import uuid
from datetime import datetime

from sqlalchemy import func, or_, select

from app.core.clock import utcnow
from app.core.security import hash_password, verify_password
from app.db import SessionLocal
from app.models import MockAdGroup, MockAdUser
from app.services.ad.base import (GROUP_CATEGORIES, GROUP_SCOPES, PRIVILEGED_GROUPS, AdUser, DirectoryError, NewUser,
                                  check_group_name, group_cn, parent_dn)


def mock_ous(base_dn: str) -> list[dict]:
    root = f"OU=Genex,{base_dn}"
    names = [
        ("Genex", root),
        ("Users", f"OU=Users,{root}"),
        ("Dhaka", f"OU=Dhaka,OU=Users,{root}"),
        ("Chattogram", f"OU=Chattogram,OU=Users,{root}"),
        ("Finance", f"OU=Finance,OU=Dhaka,OU=Users,{root}"),
        ("IT", f"OU=IT,OU=Dhaka,OU=Users,{root}"),
        ("Disabled Users", f"OU=Disabled Users,{root}"),
    ]
    return [{"name": n, "dn": dn} for n, dn in names]


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class MockDirectory:
    def __init__(self, base_dn: str, upn_suffix: str):
        self.base_dn = base_dn
        self.upn_suffix = upn_suffix
        self.db = SessionLocal()

    def close(self) -> None:
        self.db.close()

    def _sel(self, *entities):
        """Every query is limited to this domain's subtree, so several mock domains do not see each other."""
        return select(*entities).where(MockAdUser.dn.like("%," + _like_escape(self.base_dn), escape="\\"))

    # ------------------------------------------------------------------
    def _to_user(self, m: MockAdUser) -> AdUser:
        a = m.attributes or {}
        return AdUser(
            guid=m.object_guid,
            sam=m.sam,
            display_name=m.display_name,
            dn=m.dn,
            given_name=m.given_name,
            sn=m.sn,
            upn=m.upn,
            mail=m.mail,
            enabled=m.enabled,
            locked=m.locked,
            department=a.get("department", ""),
            title=a.get("title", ""),
            office=a.get("office", ""),
            phone=a.get("phone", ""),
            mobile=a.get("mobile", ""),
            company=a.get("company", ""),
            employee_id=a.get("employee_id", ""),
            description=a.get("description", ""),
            when_created=m.when_created,
            last_logon=m.last_logon,
            groups=list(m.groups or []),
        )

    def _get(self, guid: str) -> MockAdUser:
        m = self.db.scalar(self._sel(MockAdUser).where(MockAdUser.object_guid == guid))
        if not m:
            raise DirectoryError("User not found.")
        return m

    # ------------------------------------------------------------------
    def test(self) -> str:
        count = self.db.scalar(select(func.count()).select_from(self._sel(MockAdUser.id).subquery()))
        return f"Mock directory OK ({count} users). Switch mode to 'ldap' to use the real domain."

    def users_with_display_prefix(self, prefix: str) -> list[AdUser]:
        rows = self.db.scalars(
            self._sel(MockAdUser).where(MockAdUser.display_name.like(_like_escape(prefix) + "%", escape="\\"))
        ).all()
        return [self._to_user(m) for m in rows]

    def sams_with_prefix(self, prefix: str) -> list[str]:
        return list(
            self.db.scalars(self._sel(MockAdUser.sam).where(MockAdUser.sam.like(_like_escape(prefix) + "%", escape="\\")))
        )

    def search_users(self, q: str, limit: int = 50) -> list[AdUser]:
        pattern = "%" + _like_escape(q) + "%"
        rows = self.db.scalars(
            self._sel(MockAdUser)
            .where(
                or_(
                    MockAdUser.display_name.like(pattern, escape="\\"),
                    MockAdUser.sam.like(pattern, escape="\\"),
                    MockAdUser.mail.like(pattern, escape="\\"),
                )
            )
            .order_by(MockAdUser.display_name)
            .limit(limit)
        ).all()
        return [self._to_user(m) for m in rows]

    def get_user(self, guid: str) -> AdUser | None:
        m = self.db.scalar(self._sel(MockAdUser).where(MockAdUser.object_guid == guid))
        return self._to_user(m) if m else None

    def find_by_sam(self, sam: str) -> AdUser | None:
        m = self.db.scalar(self._sel(MockAdUser).where(MockAdUser.sam == sam))
        return self._to_user(m) if m else None

    def list_ous(self) -> list[dict]:
        return mock_ous(self.base_dn)

    def all_users(self) -> list[AdUser]:
        return [self._to_user(m) for m in self.db.scalars(self._sel(MockAdUser))]

    # ---- groups (stored in mock_ad_groups; none exist until somebody creates them)
    @property
    def groups_root(self) -> str:
        return f"OU=Groups,OU=Genex,{self.base_dn}"

    def _group_rows(self) -> list[MockAdGroup]:
        return list(self.db.scalars(select(MockAdGroup).where(
            MockAdGroup.dn.like("%," + _like_escape(self.base_dn), escape="\\")).order_by(MockAdGroup.name)))

    def _gdict(self, g: MockAdGroup, counts: dict[str, int] | None = None) -> dict:
        n = (counts if counts is not None else self._counts()).get(g.dn.lower(), 0)
        return {"name": g.name, "dn": g.dn, "description": g.description, "scope": g.scope,
                "category": g.category, "member_count": n}

    def _counts(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for groups in self.db.scalars(self._sel(MockAdUser.groups)):
            for g in groups or []:
                c[g.lower()] = c.get(g.lower(), 0) + 1
        return c

    def _group(self, dn: str) -> MockAdGroup | None:
        return next((g for g in self._group_rows() if g.dn.lower() == dn.strip().lower()), None)

    def all_groups(self) -> list[dict]:
        return [{"name": g.name, "dn": g.dn} for g in self._group_rows()]

    def manageable_group(self, dn: str) -> bool:
        return self._group(dn) is not None and group_cn(dn).lower() not in PRIVILEGED_GROUPS

    def group_info(self, group_dn: str) -> dict | None:
        g = self._group(group_dn)
        return self._gdict(g) if g else None

    def create_group(self, name: str, description: str = "", scope: str = "global", category: str = "security") -> str:
        name = check_group_name(name)
        if scope not in GROUP_SCOPES or category not in GROUP_CATEGORIES:
            raise DirectoryError("Unknown group scope or category.")
        if any(g.name.lower() == name.lower() for g in self._group_rows()):
            raise DirectoryError("A group with that name already exists.")
        dn = f"CN={name},{self.groups_root}"
        self.db.add(MockAdGroup(dn=dn, name=name, description=(description or "")[:1024], scope=scope, category=category))
        self.db.commit()
        return dn

    def update_group(self, group_dn: str, name: str | None = None, description: str | None = None) -> str:
        g = self._group(group_dn)
        if not g or not self.manageable_group(g.dn):
            raise DirectoryError("This group cannot be changed from here.")
        old = g.dn
        if description is not None:
            g.description = description[:1024]
        if name is not None and name.strip() != g.name:
            name = check_group_name(name)
            if any(x.name.lower() == name.lower() and x.id != g.id for x in self._group_rows()):
                raise DirectoryError("A group with that name already exists.")
            g.name = name
            g.dn = f"CN={name},{parent_dn(old)}"
            for m in self.db.scalars(self._sel(MockAdUser)):
                if any(x.lower() == old.lower() for x in (m.groups or [])):
                    m.groups = [g.dn if x.lower() == old.lower() else x for x in m.groups]
        self.db.commit()
        return g.dn

    def delete_group(self, group_dn: str, force: bool = False) -> None:
        g = self._group(group_dn)
        if not g or not self.manageable_group(g.dn):
            raise DirectoryError("This group cannot be deleted from here.")
        for m in self.db.scalars(self._sel(MockAdUser)):
            if any(x.lower() == g.dn.lower() for x in (m.groups or [])):
                m.groups = [x for x in m.groups if x.lower() != g.dn.lower()]
        self.db.delete(g)
        self.db.commit()

    def group_members(self, group_dn: str) -> list[AdUser]:
        return [self._to_user(m) for m in self.db.scalars(self._sel(MockAdUser)) if group_dn.lower() in
                [g.lower() for g in (m.groups or [])]]

    def add_to_group(self, guid: str, group_dn: str) -> None:
        if not self.manageable_group(group_dn):
            raise DirectoryError("This group cannot be changed from here.")
        m = self._get(guid)
        if group_dn.lower() not in [g.lower() for g in (m.groups or [])]:
            m.groups = [*(m.groups or []), group_dn]
            self.db.commit()

    def remove_from_group(self, guid: str, group_dn: str) -> None:
        if not self.manageable_group(group_dn):
            raise DirectoryError("This group cannot be changed from here.")
        m = self._get(guid)
        m.groups = [g for g in (m.groups or []) if g.lower() != group_dn.lower()]
        self.db.commit()

    def list_groups(self, q: str = "", limit: int = 50) -> list[dict]:
        counts = self._counts()
        rows = [g for g in self._group_rows() if not q or q.lower() in g.name.lower()]
        return [self._gdict(g, counts) for g in rows[:limit]]

    def resolve_group(self, name_or_dn: str) -> str | None:
        v = name_or_dn.strip().lower()
        for g in self._group_rows():
            if v in (g.name.lower(), g.dn.lower()):
                return g.dn
        return None

    def ou_exists(self, dn: str) -> bool:
        return any(o["dn"].lower() == dn.strip().lower() for o in mock_ous(self.base_dn))

    def cn_exists(self, ou_dn: str, cn: str) -> bool:
        rows = self.db.scalars(self._sel(MockAdUser).where(MockAdUser.cn == cn)).all()
        return any(parent_dn(m.dn).lower() == ou_dn.lower() for m in rows)

    def attr_exists(self, attr: str, value: str) -> bool:
        if not value:
            return False
        if attr == "userPrincipalName":
            return bool(self.db.scalar(self._sel(MockAdUser.id).where(MockAdUser.upn == value)))
        if attr == "mail":
            return bool(self.db.scalar(self._sel(MockAdUser.id).where(MockAdUser.mail == value)))
        if attr == "sAMAccountName":
            return bool(self.db.scalar(self._sel(MockAdUser.id).where(MockAdUser.sam == value)))
        if attr == "displayName":
            return bool(self.db.scalar(self._sel(MockAdUser.id).where(MockAdUser.display_name == value)))
        if attr == "employeeID":
            rows = self.db.scalars(self._sel(MockAdUser.attributes)).all()
            return any((a or {}).get("employee_id") == value for a in rows)
        raise DirectoryError(f"Unsupported attribute {attr}")

    def create_user(self, u: NewUser) -> str:
        if self.attr_exists("sAMAccountName", u.sam):
            raise DirectoryError(f"sAMAccountName '{u.sam}' already exists.")
        if not self.ou_exists(u.ou_dn):
            raise DirectoryError(f"OU does not exist: {u.ou_dn}")
        if self.cn_exists(u.ou_dn, u.cn):
            raise DirectoryError(f"An object named '{u.cn}' already exists in this OU.")
        dn = f"CN={u.cn.replace(',', chr(92) + ',')},{u.ou_dn}"
        m = MockAdUser(
            object_guid=str(uuid.uuid4()),
            sam=u.sam,
            display_name=u.display_name,
            cn=u.cn,
            given_name=u.given_name,
            sn=u.sn,
            upn=u.upn,
            mail=u.mail,
            dn=dn,
            enabled=True,
            must_change_password=u.must_change_password,
            password_hash=hash_password(u.password),
            groups=list(u.group_dns),
            attributes={
                "object_class": u.object_class,
                "department": u.department,
                "title": u.title,
                "office": u.office,
                "phone": u.phone,
                "mobile": u.mobile,
                "company": u.company,
                "employee_id": u.employee_id,
                "description": u.description,
            },
            when_created=utcnow(),
        )
        self.db.add(m)
        self.db.commit()
        return dn

    def inspect_user(self, sam: str) -> dict | None:
        m = self.db.scalar(self._sel(MockAdUser).where(func.lower(MockAdUser.sam) == sam.lower()))
        if not m:
            return None
        oc = (m.attributes or {}).get("object_class", "user")
        chain = ["top", "person", "organizationalPerson", "user"] + (["inetOrgPerson"] if oc == "inetOrgPerson" else [])
        base = ",".join(p for p in self.base_dn.split(",") if p.upper().startswith("DC="))
        return {
            "dn": m.dn, "guid": m.object_guid, "sid": f"S-1-5-21-1-2-3-{1000 + m.id}",
            "object_classes": chain, "object_category": f"CN=Person,CN=Schema,CN=Configuration,{base}",
            "sam_account_type": 805306368, "enabled": m.enabled,
            "pwd_last_set": 0 if m.must_change_password else 133000000000000000,
            "upn": m.upn, "groups": list(m.groups or []),
        }

    def update_user(self, guid: str, changes: dict[str, str]) -> None:
        m = self._get(guid)
        attributes = dict(m.attributes or {})
        for key, value in changes.items():
            if key in ("given_name", "sn", "display_name", "mail"):
                setattr(m, key, value)
            else:
                attributes[key] = value
        m.attributes = attributes
        self.db.commit()

    def set_enabled(self, guid: str, enabled: bool) -> None:
        m = self._get(guid)
        m.enabled = enabled
        self.db.commit()

    def unlock(self, guid: str) -> None:
        m = self._get(guid)
        m.locked = False
        self.db.commit()

    def reset_password(self, guid: str, password: str, must_change: bool) -> None:
        m = self._get(guid)
        m.password_hash = hash_password(password)
        m.must_change_password = must_change
        m.locked = False
        self.db.commit()

    def authenticate(self, sam: str, password: str) -> bool:
        if not password:
            return False
        m = self.db.scalar(self._sel(MockAdUser).where(MockAdUser.sam == sam))
        return bool(m and m.enabled and not m.locked and verify_password(password, m.password_hash))
