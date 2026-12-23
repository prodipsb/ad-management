"""Route-level authorization: the server refuses actions the caller's role does not grant."""

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.services import workflow
from tests.conftest import DOM, FakeAd, make_user

OU = FakeAd.OU


@pytest.fixture()
def client(db, ad, settings_row, monkeypatch):
    @contextmanager
    def fake_dir(_db, _s=None):
        yield ad

    monkeypatch.setattr("app.api.requests.directory_for", fake_dir)
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)  # no lifespan: no Redis needed
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    yield c
    app.dependency_overrides.clear()


def as_user(user):
    app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture()
def staged(db):
    users = {
        "prod": make_user(db, "prod", ["request.create", "request.view"]),
        "soc": make_user(db, "soc", ["request.soc_edit", "request.view"]),
        "conf": make_user(db, "conf", ["request.confirm", "request.view"]),
        "appr": make_user(db, "appr", ["request.approve", "request.view"]),
        "it": make_user(db, "it", ["request.provision", "request.view"]),
        "auditor": make_user(db, "auditor", ["request.view"]),
    }
    r = workflow.create_request(db, users["prod"], domain_id=DOM, first_name="Al", last_name="Ro", display_name="Al Ro",
                                sam="genex.alro12345", upn="genex.alro12345@example.test", ou_dn=OU)
    db.commit()
    return users, r


def test_each_step_only_for_its_role(client, staged):
    users, r = staged
    p = f"/api/v1/requests/{r.id}"
    cases = [("soc", "prod", "/submit", {}), ("conf", "soc", "/confirm", {"version_no": 1}),
             ("appr", "conf", "/approve", {"version_no": 1}), ("it", "appr", "/provision", {})]
    for _allowed, denied, path, body in cases:
        as_user(users[denied])
        assert client.post(p + path, json=body).status_code == 403, path
    as_user(users["auditor"])
    assert client.post(p + "/versions", json={"display_name": "x", "sam": "y", "upn": "y@z.co", "ou_dn": OU}).status_code == 403
    assert client.get(p).status_code == 200  # read-only is fine


def test_end_to_end_over_http(client, staged, db):
    users, r = staged
    p = f"/api/v1/requests/{r.id}"
    as_user(users["soc"])
    assert client.post(p + "/versions", json={"display_name": "Al Ro", "sam": "genex.alro54321",
                                              "upn": "genex.alro54321@example.test", "ou_dn": OU,
                                              "comment": "new login"}).status_code == 201
    assert client.post(p + "/submit").status_code == 200
    as_user(users["conf"])
    assert client.post(p + "/confirm", json={"version_no": 1}).status_code == 409  # stale version
    assert client.post(p + "/confirm", json={"version_no": 2}).status_code == 200
    as_user(users["appr"])
    assert client.post(p + "/approve", json={"version_no": 2}).status_code == 200
    as_user(users["it"])
    out = client.post(p + "/provision")
    assert out.status_code == 200 and out.json()["status"] == "provisioned"
    assert "password" not in out.text.lower()
    assert client.post(p + "/provision").status_code == 409


def test_csrf_required(client, staged):
    users, r = staged
    as_user(users["soc"])
    client.headers.pop("x-csrf-token")
    assert client.post(f"/api/v1/requests/{r.id}/submit").status_code == 403


def test_reject_without_reason_is_422_or_409(client, staged, db):
    users, r = staged
    workflow.submit_to_production(db, users["soc"], r.id)
    workflow.confirm(db, users["conf"], r.id, 1)
    db.commit()
    as_user(users["appr"])
    res = client.post(f"/api/v1/requests/{r.id}/reject", json={"version_no": 1, "reason": ""})
    assert res.status_code == 422
