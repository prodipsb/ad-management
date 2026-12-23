import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production-0123456789")
os.environ.setdefault("ENCRYPTION_KEY", "Qk5xV2hZcEVuT0xGaGxhRkhSTUxXc2R0YkZJdm1XUk4=")  # throwaway Fernet key
os.environ.setdefault("DB_PASSWORD", "x")

import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import AdSettings, AppUser, Permission, Role
from app.services.ad.base import AdUser, DirectoryError, NewUser, parent_dn


DOM = 1  # id of the first AdSettings row (settings_row fixture)


class FakeAd:
    """In-memory directory with the behaviour the provisioning flow relies on."""

    OU = "OU=Agents,DC=example,DC=test"

    def __init__(self):
        self.users: dict[str, dict] = {}
        self.groups = {"VPN Users": f"CN=VPN Users,OU=Groups,DC=example,DC=test"}
        self.create_calls = 0
        self.group_writes: list[tuple[str, str]] = []
        self.fail_create: str | None = None
        self.break_class = False  # create as plain `user`, making verification fail
        self.passwords: dict[str, str] = {}
        self.must_change: dict[str, bool] = {}

    def _find(self, sam):
        return self.users.get(sam.lower())

    def find_by_sam(self, sam):
        u = self._find(sam)
        return AdUser(guid=u["guid"], sam=u["sam"], display_name=u["display"], dn=u["dn"], upn=u["upn"],
                      enabled=u["enabled"]) if u else None

    # --- profile / group management
    def get_user(self, guid):
        for u in self.users.values():
            if u["guid"] == guid:
                return AdUser(guid=guid, sam=u["sam"], display_name=u["display"], dn=u["dn"], upn=u["upn"],
                              enabled=u["enabled"], groups=list(u["groups"]))
        return None

    def manageable_group(self, dn):
        from app.services.ad.base import group_manageable

        return group_manageable(dn, "OU=Groups,DC=example,DC=test")

    def add_to_group(self, guid, group_dn):
        self.group_writes.append(("add", group_dn))
        for u in self.users.values():
            if u["guid"] == guid and group_dn not in u["groups"]:
                u["groups"].append(group_dn)

    def remove_from_group(self, guid, group_dn):
        self.group_writes.append(("remove", group_dn))
        for u in self.users.values():
            if u["guid"] == guid:
                u["groups"] = [g for g in u["groups"] if g != group_dn]

    def group_members(self, group_dn):
        return [self.get_user(u["guid"]) for u in self.users.values() if group_dn in u["groups"]]

    def users_with_display_prefix(self, prefix):
        return [self.find_by_sam(u["sam"]) for u in self.users.values() if u["display"].lower().startswith(prefix.lower())]

    def sams_with_prefix(self, prefix):
        return [u["sam"] for u in self.users.values() if u["sam"].lower().startswith(prefix.lower())]

    def attr_exists(self, attr, value):
        key = {"sAMAccountName": "sam", "userPrincipalName": "upn", "displayName": "display"}[attr]
        return any(u[key].lower() == value.lower() for u in self.users.values())

    def ou_exists(self, dn):
        return dn.lower() == self.OU.lower()

    def cn_exists(self, ou, cn):
        return any(u["dn"].lower() == f"cn={cn},{ou}".lower() for u in self.users.values())

    def resolve_group(self, name):
        if name in self.groups.values():
            return name
        return self.groups.get(name)

    def create_user(self, u: NewUser):
        self.create_calls += 1
        if self.fail_create:
            raise DirectoryError(self.fail_create)
        dn = f"CN={u.cn},{u.ou_dn}"
        self.users[u.sam.lower()] = {
            "sam": u.sam, "display": u.display_name, "dn": dn, "upn": u.upn, "guid": str(uuid.uuid4()),
            "enabled": True, "cls": "user" if self.break_class else u.object_class, "groups": list(u.group_dns),
            "must_change": u.must_change_password,
        }
        self.passwords[u.sam.lower()] = u.password
        return dn

    def inspect_user(self, sam):
        u = self._find(sam)
        if not u:
            return None
        chain = ["top", "person", "organizationalPerson", "user"] + (["inetOrgPerson"] if u["cls"] == "inetOrgPerson" else [])
        return {"dn": u["dn"], "guid": u["guid"], "sid": "S-1-5-21-1-2-3-1001", "object_classes": chain,
                "object_category": "CN=Person,CN=Schema,CN=Configuration,DC=example,DC=test",
                "sam_account_type": 805306368, "enabled": u["enabled"], "pwd_last_set": 0 if u["must_change"] else 1,
                "upn": u["upn"], "groups": u["groups"]}

    def reset_password(self, guid, password, must_change):
        if self.fail_create == "reset":
            raise DirectoryError("policy")
        self.passwords[guid] = password

    def close(self):
        pass


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    s = Session()
    yield s
    s.close()
    engine.dispose()


@pytest.fixture()
def ad():
    return FakeAd()


@pytest.fixture()
def settings_row(db):
    s = AdSettings(name="Default", is_default=True, mode="ldap", object_class="inetOrgPerson", inetorg_validated=True, upn_suffix="example.test",
                   default_ou=FakeAd.OU)
    db.add(s)
    db.commit()
    return s


def make_user(db, name, perms=(), email=None, ou_scopes=None, domains=None):
    role = Role(name=f"role-{name}")
    role.permissions = []
    for code in perms:
        p = db.query(Permission).filter_by(code=code).first() or Permission(code=code)
        role.permissions.append(p)
    if ou_scopes:
        from app.models import RoleOuScope

        role.ou_scopes = [RoleOuScope(ou_dn=o) for o in ou_scopes]
    # Default: access to every domain that exists (tests that care about isolation pass `domains` explicitly).
    doms = list(db.query(AdSettings).all()) if domains is None else domains
    u = AppUser(username=name, email=email or f"{name}@example.test", roles=[role], domains=doms)
    db.add_all([role, u])
    db.commit()
    return u


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    """Audit writes to MySQL via its own session and the secret store needs Redis: stub both."""
    store: dict[str, str] = {}
    monkeypatch.setattr("app.services.provision_flow.audit", lambda *a, **k: None)
    monkeypatch.setattr("app.services.password_reset.audit", lambda *a, **k: None)
    monkeypatch.setattr("app.api.requests.audit", lambda *a, **k: None)
    monkeypatch.setattr("app.services.secret_store.put", lambda key, secret, ttl=0: store.__setitem__(key, secret))
    monkeypatch.setattr("app.services.secret_store.pop", lambda key: store.pop(key, None))
    monkeypatch.setattr("app.services.secret_store.peek", lambda key: store.get(key))
    monkeypatch.setattr("app.services.secret_store.discard", lambda key: store.pop(key, None))
    return SimpleNamespace(secrets=store)
