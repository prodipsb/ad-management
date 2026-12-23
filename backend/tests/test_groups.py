from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdSettings, PasswordResetLog
from app.services import supervision
from tests.conftest import DOM, FakeAd, make_user

VPN = "CN=VPN Users,OU=Groups,DC=example,DC=test"
DA = "CN=Domain Admins,OU=Groups,DC=example,DC=test"      # inside the groups OU but administrative
OUTSIDE = "CN=Helpdesk,CN=Users,DC=example,DC=test"       # outside the groups OU
G1 = "11111111-1111-1111-1111-111111111111"


@pytest.fixture()
def client(db, ad, settings_row, monkeypatch):
    @contextmanager
    def fake_dir(_db, _s=None):
        yield ad

    monkeypatch.setattr("app.api.ad.directory_for", fake_dir)
    monkeypatch.setattr("app.api.ad.audit", lambda *a, **k: log.append((a, k)))
    log = []
    ad.users["genex.emp1"] = {"sam": "genex.emp1", "display": "Emp One", "dn": f"CN=Emp One,{FakeAd.OU}", "upn": "e@x",
                              "guid": G1, "enabled": True, "cls": "inetOrgPerson", "groups": [DA, OUTSIDE],
                              "must_change": False}
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    c.audit = log
    yield c
    app.dependency_overrides.clear()


def as_user(u):
    app.dependency_overrides[get_current_user] = lambda: u


def test_add_and_remove_are_idempotent_and_audited(client, db, ad):
    it = make_user(db, "it", ["ad.user.view", "ad.group.manage"])
    as_user(it)
    r = client.post(f"/api/v1/ad/users/{G1}/groups", json={"group_dn": VPN})
    assert r.status_code == 200 and r.json()["changed"] is True
    assert VPN in ad.users["genex.emp1"]["groups"]
    assert client.post(f"/api/v1/ad/users/{G1}/groups", json={"group_dn": VPN}).json()["changed"] is False
    assert ad.group_writes == [("add", VPN)]  # the second call wrote nothing
    r = client.delete(f"/api/v1/ad/users/{G1}/groups", params={"group_dn": VPN})
    assert r.status_code == 200 and r.json()["changed"] is True and VPN not in ad.users["genex.emp1"]["groups"]
    assert [a[1] for a, _ in client.audit] == ["ad.group.add_member"] * 2 + ["ad.group.remove_member"]


def test_administrative_and_out_of_scope_groups_are_refused(client, db, ad):
    it = make_user(db, "it", ["ad.user.view", "ad.group.manage"])
    as_user(it)
    for dn in (DA, OUTSIDE):
        assert client.post(f"/api/v1/ad/users/{G1}/groups", json={"group_dn": dn}).status_code == 403
        assert client.delete(f"/api/v1/ad/users/{G1}/groups", params={"group_dn": dn}).status_code == 403
    assert client.post(f"/api/v1/ad/users/{G1}/groups",
                       json={"group_dn": "CN=Nope,OU=Groups,DC=example,DC=test"}).status_code == 404
    assert ad.group_writes == []
    assert DA in ad.users["genex.emp1"]["groups"]  # membership untouched


def test_needs_manage_permission_and_user_scope(client, db, ad):
    viewer = make_user(db, "viewer", ["ad.user.view"])
    as_user(viewer)
    assert client.post(f"/api/v1/ad/users/{G1}/groups", json={"group_dn": VPN}).status_code == 403
    scoped = make_user(db, "scoped", ["ad.user.view", "ad.group.manage"], ou_scopes=["OU=Elsewhere,DC=example,DC=test"])
    as_user(scoped)
    assert client.post(f"/api/v1/ad/users/{G1}/groups", json={"group_dn": VPN}).status_code == 403
    assert client.get(f"/api/v1/ad/users/{G1}/profile").status_code == 403
    assert ad.group_writes == []


def test_other_domain_is_unreachable(client, db):
    other = AdSettings(name="Other", mode="mock", base_dn="DC=o,DC=test")
    db.add(other)
    db.commit()
    only_a = make_user(db, "oa", ["ad.user.view", "ad.group.manage"], domains=[db.get(AdSettings, DOM)])
    as_user(only_a)
    assert client.post(f"/api/v1/ad/users/{G1}/groups?domain_id={other.id}", json={"group_dn": VPN}).status_code == 404
    assert client.get(f"/api/v1/ad/users/{G1}/profile?domain_id={other.id}").status_code == 404


def test_profile_sections_follow_permissions(client, db, ad):
    sup = make_user(db, "sup", ["supervisor.view"])
    admin = make_user(db, "adm", ["supervisor.manage"])
    supervision.assign(db, admin, domain_id=DOM, employee_sam="genex.emp1", supervisor_id=sup.id)
    db.add(PasswordResetLog(domain_id=DOM, requester_name="x", target_sam="genex.emp1", target_guid=G1,
                            reset_result="success", delivery_result="sent"))
    db.commit()
    basic = make_user(db, "basic", ["ad.user.view"])
    as_user(basic)
    p = client.get(f"/api/v1/ad/users/{G1}/profile").json()
    assert p["supervisor"] is None and p["requests"] is None and p["resets"] is None and not p["can_manage_groups"]
    names = {g["name"]: g["manageable"] for g in p["groups"]}
    assert names == {"Domain Admins": False, "Helpdesk": False}  # shown, but flagged not changeable
    full = make_user(db, "full", ["ad.user.view", "supervisor.view", "supervisor.manage", "request.view", "audit.view",
                                  "ad.group.manage"])
    as_user(full)
    p = client.get(f"/api/v1/ad/users/{G1}/profile").json()
    assert p["supervisor"]["username"] == "sup" and p["requests"] == [] and len(p["resets"]) == 1
    assert p["can_manage_groups"] is True
    assert "password" not in str(p).lower()


def test_group_members_respects_scope(client, db, ad):
    ad.users["genex.emp1"]["groups"].append(VPN)
    ad.users["genex.far"] = {"sam": "genex.far", "display": "Far", "dn": "CN=Far,OU=Other,DC=example,DC=test", "upn": "f@x",
                             "guid": "22222222-2222-2222-2222-222222222222", "enabled": True, "cls": "user",
                             "groups": [VPN], "must_change": False}
    full = make_user(db, "full", ["ad.user.view"])
    as_user(full)
    assert len(client.get("/api/v1/ad/group-members", params={"group_dn": VPN}).json()["members"]) == 2
    scoped = make_user(db, "sc", ["ad.user.view"], ou_scopes=[FakeAd.OU])
    as_user(scoped)
    m = client.get("/api/v1/ad/group-members", params={"group_dn": VPN}).json()["members"]
    assert [x["sam"] for x in m] == ["genex.emp1"]
    assert client.get("/api/v1/ad/group-members", params={"group_dn": "CN=X,OU=Groups,DC=example,DC=test"}).status_code == 404
