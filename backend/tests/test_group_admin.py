from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import ProvisionRequest, UserTemplate
from app.services.ad.base import DirectoryError, check_group_name
from app.services.ad.mock import MockDirectory
from tests.conftest import DOM, FakeAd, make_user

G1 = "11111111-1111-1111-1111-111111111111"
VPN = "CN=VPN Users,OU=Groups,DC=example,DC=test"


@pytest.fixture()
def client(db, ad, settings_row, monkeypatch):
    @contextmanager
    def fake_dir(_db, _s=None):
        yield ad

    log = []
    monkeypatch.setattr("app.api.ad.directory_for", fake_dir)
    monkeypatch.setattr("app.api.ad.audit", lambda *a, **k: log.append((a, k)))
    ad.users["genex.emp1"] = {"sam": "genex.emp1", "display": "Emp One", "dn": f"CN=Emp One,{FakeAd.OU}", "upn": "e@x",
                              "guid": G1, "enabled": True, "cls": "inetOrgPerson", "groups": [], "must_change": False}
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    c.audit = log
    yield c
    app.dependency_overrides.clear()


def as_user(u):
    app.dependency_overrides[get_current_user] = lambda: u


def test_group_admin_needs_its_own_permission(client, db):
    as_user(make_user(db, "member-only", ["ad.user.view", "ad.group.manage"]))
    assert client.post("/api/v1/ad/groups", json={"name": "Team A"}).status_code == 403
    assert client.patch("/api/v1/ad/groups", json={"group_dn": VPN, "description": "x"}).status_code == 403
    assert client.delete("/api/v1/ad/groups", params={"group_dn": VPN}).status_code == 403


def test_create_update_delete_flow_is_audited(client, db, ad):
    as_user(make_user(db, "adm", ["ad.user.view", "ad.group.admin"]))
    r = client.post("/api/v1/ad/groups", json={"name": "Team A", "description": "d"})
    assert r.status_code == 201
    dn = r.json()["dn"]
    assert client.post("/api/v1/ad/groups", json={"name": "Team A"}).status_code == 409
    r = client.patch("/api/v1/ad/groups", json={"group_dn": dn, "name": "Team B"})
    assert r.status_code == 200 and r.json()["dn"].startswith("CN=Team B,")
    r = client.delete("/api/v1/ad/groups", params={"group_dn": r.json()["dn"]})
    assert r.status_code == 200 and "Team B" not in ad.groups
    assert [a[1] for a, _ in client.audit] == ["ad.group.create", "ad.group.create", "ad.group.update", "ad.group.delete"]
    assert all(k.get("domain_id") == DOM for _, k in client.audit)


@pytest.mark.parametrize("name", ["", "a,b", "x=y", "Domain Admins", "a" * 65, "#hash", "a\\b"])
def test_bad_names_are_refused(client, db, name):
    as_user(make_user(db, "adm", ["ad.user.view", "ad.group.admin"]))
    assert client.post("/api/v1/ad/groups", json={"name": name or " "}).status_code in (422, 502)
    with pytest.raises(DirectoryError):
        check_group_name(name)


def test_non_empty_delete_needs_force(client, db, ad):
    as_user(make_user(db, "adm", ["ad.user.view", "ad.group.admin"]))
    ad.users["genex.emp1"]["groups"] = [VPN]
    r = client.delete("/api/v1/ad/groups", params={"group_dn": VPN})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "GROUP_NOT_EMPTY" and r.json()["detail"]["member_count"] == 1
    assert VPN in ad.groups.values()
    assert client.delete("/api/v1/ad/groups", params={"group_dn": VPN, "force": True}).status_code == 200
    assert ad.users["genex.emp1"]["groups"] == []


def test_group_used_by_open_request_or_template_is_protected(client, db, ad):
    as_user(make_user(db, "adm", ["ad.user.view", "ad.group.admin"]))
    db.add(UserTemplate(name="T1", groups=["VPN Users"]))
    db.commit()
    r = client.delete("/api/v1/ad/groups", params={"group_dn": VPN})
    assert r.status_code == 409 and "template 'T1'" in r.json()["detail"]
    r = client.patch("/api/v1/ad/groups", json={"group_dn": VPN, "name": "VPN 2"})
    assert r.status_code == 409
    # description changes do not break references
    assert client.patch("/api/v1/ad/groups", json={"group_dn": VPN, "description": "new"}).status_code == 200


def test_unknown_group_is_404_and_privileged_is_never_touched(client, db, ad):
    as_user(make_user(db, "adm", ["ad.user.view", "ad.group.admin"]))
    assert client.delete("/api/v1/ad/groups", params={"group_dn": "CN=Nope,OU=Groups,DC=example,DC=test"}).status_code == 404
    ad.groups["Domain Admins"] = "CN=Domain Admins,OU=Groups,DC=example,DC=test"
    assert client.delete("/api/v1/ad/groups", params={"group_dn": ad.groups["Domain Admins"]}).status_code == 403
    assert client.patch("/api/v1/ad/groups", json={"group_dn": ad.groups["Domain Admins"], "description": "x"}).status_code == 403
    assert "Domain Admins" in ad.groups


# ------------------------------------------------------------------ built-in test directory
@pytest.fixture()
def mock(db, monkeypatch):
    monkeypatch.setattr("app.services.ad.mock.SessionLocal", lambda: db)
    return MockDirectory("DC=lab,DC=test", "lab.test")


def test_mock_directory_starts_with_no_groups_and_supports_crud(mock):
    assert mock.list_groups() == []
    dn = mock.create_group("Finance Team", "desc")
    assert dn == "CN=Finance Team,OU=Groups,OU=Genex,DC=lab,DC=test"
    assert mock.resolve_group("finance team") == dn
    with pytest.raises(DirectoryError):
        mock.create_group("FINANCE TEAM")
    assert mock.list_groups()[0]["description"] == "desc"
    new = mock.update_group(dn, name="Finance", description="d2")
    assert new.startswith("CN=Finance,") and mock.resolve_group(dn) is None
    mock.delete_group(new)
    assert mock.list_groups() == []


def test_mock_rename_and_delete_keep_member_lists_consistent(mock, db):
    from app.models import MockAdUser

    dn = mock.create_group("Ops")
    db.add(MockAdUser(object_guid=G1, sam="genex.a", display_name="A", cn="A", dn="CN=A,OU=Users,DC=lab,DC=test",
                      groups=[dn]))
    db.commit()
    assert mock.list_groups()[0]["member_count"] == 1
    new = mock.update_group(dn, name="Ops2")
    assert db.query(MockAdUser).one().groups == [new]
    mock.delete_group(new)
    assert db.query(MockAdUser).one().groups == []
