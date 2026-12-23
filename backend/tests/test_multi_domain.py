"""Domain isolation: a caller only ever reaches data and directories of domains they were given."""

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdSettings, SupervisorAssignment
from app.services import password_reset, supervision, workflow
from tests.conftest import FakeAd, make_user

OU = FakeAd.OU
DOM_A, DOM_B = 1, 2


@pytest.fixture()
def two(db, settings_row):
    """Domain 1 (settings_row) and a second validated domain."""
    b = AdSettings(name="Second", mode="ldap", object_class="inetOrgPerson", inetorg_validated=True,
                   upn_suffix="other.test", default_ou=OU)
    db.add(b)
    db.commit()
    assert (settings_row.id, b.id) == (DOM_A, DOM_B)
    return settings_row, b


@pytest.fixture()
def client(db, ad, two, monkeypatch):
    @contextmanager
    def fake_dir(_db, _s=None):
        yield ad

    for mod in ("requests", "supervisors", "ad"):
        monkeypatch.setattr(f"app.api.{mod}.directory_for", fake_dir)
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    yield c
    app.dependency_overrides.clear()


def as_user(u):
    app.dependency_overrides[get_current_user] = lambda: u


def new_req(db, creator, domain, sam="genex.zed1"):
    r = workflow.create_request(db, creator, domain_id=domain, first_name="Zed", last_name="One",
                                display_name="Zed One", sam=sam, upn=f"{sam}@x.test", ou_dn=OU)
    db.commit()
    return r


def test_user_cannot_read_another_domains_request(client, db):
    a_only = make_user(db, "a_only", ["request.view"], domains=[db.get(AdSettings, DOM_A)])
    prod = make_user(db, "prod", ["request.create"])
    r = new_req(db, prod, DOM_B)
    as_user(a_only)
    assert client.get(f"/api/v1/requests/{r.id}").status_code == 404
    assert client.get("/api/v1/requests").json()["total"] == 0
    assert client.get(f"/api/v1/requests?domain_id={DOM_B}").status_code == 404  # same answer as "no such domain"


def test_workflow_actions_are_refused_across_domains(client, db):
    soc_a = make_user(db, "soc_a", ["request.soc_edit", "request.view"], domains=[db.get(AdSettings, DOM_A)])
    r = new_req(db, make_user(db, "p", ["request.create"]), DOM_B)
    as_user(soc_a)
    for path in ("/submit", "/check"):
        assert client.post(f"/api/v1/requests/{r.id}{path}").status_code == 404, path
    body = {"display_name": "x", "sam": "y", "upn": "y@z.co", "ou_dn": OU}
    assert client.post(f"/api/v1/requests/{r.id}/versions", json=body).status_code == 404
    it_a = make_user(db, "it_a", ["request.provision"], domains=[db.get(AdSettings, DOM_A)])
    as_user(it_a)
    assert client.post(f"/api/v1/requests/{r.id}/provision").status_code == 404


def test_create_request_in_a_domain_you_do_not_have_is_refused(client, db):
    prod = make_user(db, "prod_a", ["request.create"], domains=[db.get(AdSettings, DOM_A)])
    as_user(prod)
    res = client.post(f"/api/v1/requests?domain_id={DOM_B}",
                      json={"first_name": "Al", "last_name": "Ro", "ou_dn": OU})
    assert res.status_code == 404


def test_request_is_created_in_the_chosen_domain(client, db, ad):
    prod = make_user(db, "prod_ab", ["request.create", "request.view"])
    as_user(prod)
    res = client.post(f"/api/v1/requests?domain_id={DOM_B}",
                      json={"first_name": "Al", "last_name": "Ro", "ou_dn": OU})
    assert res.status_code == 201, res.text
    assert res.json()["domain_id"] == DOM_B
    assert res.json()["current"]["upn"].endswith("@other.test")  # that domain's own UPN suffix


def test_same_login_may_exist_in_two_domains_but_not_twice_in_one(db, two):
    p = make_user(db, "p", ["request.create"])
    new_req(db, p, DOM_A, "genex.same")
    new_req(db, p, DOM_B, "genex.same")  # different domain: fine
    with pytest.raises(workflow.WorkflowError):
        new_req(db, p, DOM_A, "genex.same")


def test_disabled_domain_is_refused(client, db):
    db.get(AdSettings, DOM_B).is_active = False
    db.commit()
    prod = make_user(db, "prod_all", ["request.create"])
    as_user(prod)
    res = client.post(f"/api/v1/requests?domain_id={DOM_B}", json={"first_name": "A", "last_name": "B", "ou_dn": OU})
    assert res.status_code == 409


def test_supervisor_assignment_is_per_domain(db, ad, two, monkeypatch):
    sup = make_user(db, "sup", ["password.reset.assigned"])
    admin = make_user(db, "adm", ["supervisor.manage"])
    supervision.assign(db, admin, domain_id=DOM_A, employee_sam="genex.emp1", supervisor_id=sup.id)
    db.commit()
    assert supervision.is_assigned(db, DOM_A, sup.id, "genex.emp1")
    assert not supervision.is_assigned(db, DOM_B, sup.id, "genex.emp1")
    # the same login in the other domain is a different person: not resettable through the domain-A mapping
    ad.users["genex.emp1"] = {"sam": "genex.emp1", "display": "E", "dn": f"CN=E,{OU}", "upn": "e@x", "guid": "g1",
                              "enabled": True, "cls": "inetOrgPerson", "groups": [], "must_change": False}
    monkeypatch.setattr("app.services.mailer.enabled", lambda: True)
    with pytest.raises(workflow.WorkflowError) as e:
        password_reset.reset(db, ad, sup, DOM_B, "genex.emp1", "supervisor")
    assert e.value.status == 403
    assert db.query(SupervisorAssignment).filter_by(domain_id=DOM_B).count() == 0


def test_domain_management_endpoints(client, db):
    plain = make_user(db, "plain", ["settings.manage"])
    as_user(plain)
    body = {"name": "Third", "mode": "mock", "base_dn": "DC=third,DC=test"}
    assert client.post("/api/v1/domains", json=body).status_code == 403  # needs domain.manage
    admin = make_user(db, "domadm", ["domain.manage", "settings.manage"])
    as_user(admin)
    made = client.post("/api/v1/domains", json=body)
    assert made.status_code == 201 and made.json()["inetorg_validated"] is False  # never inherits a release
    assert client.post("/api/v1/domains", json=body).status_code == 409  # duplicate name
    did = made.json()["id"]
    assert client.patch(f"/api/v1/domains/{DOM_A}", json={"is_active": False}).status_code == 409  # default
    assert client.post(f"/api/v1/domains/{did}/default").status_code == 200
    assert db.get(AdSettings, DOM_A).is_default is False
    assert client.delete(f"/api/v1/domains/{did}").status_code == 409  # now the default
    # history blocks removal of a used domain
    new_req(db, make_user(db, "p", ["request.create"]), DOM_B)
    assert client.delete(f"/api/v1/domains/{DOM_B}").status_code == 409
    empty = client.post("/api/v1/domains", json={**body, "name": "Empty", "base_dn": "DC=e,DC=test"}).json()["id"]
    assert client.delete(f"/api/v1/domains/{empty}").status_code == 200


def test_domain_list_shows_only_what_the_caller_may_use(client, db):
    only_b = make_user(db, "only_b", [], domains=[db.get(AdSettings, DOM_B)])
    as_user(only_b)
    assert [d["id"] for d in client.get("/api/v1/domains").json()] == [DOM_B]
    nobody = make_user(db, "nobody", [], domains=[])
    as_user(nobody)
    assert client.get("/api/v1/domains").json() == []
    assert client.get("/api/v1/ad/ous").status_code in (403,)  # no permission or no domain: either way, refused
