import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdSettings, AuditLog, Permission, Role
from app.seed import grant_default_permissions
from app.services import audit as audit_mod
from app.core.domains import current_domain, domain_for
from tests.conftest import make_user


@pytest.fixture()
def client(db, settings_row):
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    yield c
    app.dependency_overrides.clear()


def test_direct_bulk_create_is_off_by_default(client, db, monkeypatch):
    assert settings.allow_direct_bulk_create is False
    u = make_user(db, "bulk", ["ad.import.create", "ad.import.check"])
    app.dependency_overrides[get_current_user] = lambda: u
    r = client.post("/api/v1/imports/1/execute")
    assert r.status_code == 409 and "Requests" in r.json()["detail"]
    r = client.post("/api/v1/imports", data={"mode": "create"}, files={"file": ("a.csv", b"x\n1\n", "text/csv")})
    assert r.status_code == 409
    # check-only imports are unaffected by the switch
    r = client.post("/api/v1/imports", data={"mode": "check"}, files={"file": ("a.csv", b"x\n1\n", "text/csv")})
    assert r.status_code != 409


def test_a_queued_create_job_does_not_run_when_the_switch_is_off(db, settings_row, monkeypatch):
    from app.models import ImportJob
    from app.services import imports as svc

    job = ImportJob(domain_id=1, mode="create", file_name="a.csv", file_hash="h", status="queued")
    db.add(job)
    db.commit()
    monkeypatch.setattr(svc, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    svc.execute_job(job.id)
    assert db.get(ImportJob, job.id).status == "failed"


def test_audit_records_the_domain_of_the_request(db, settings_row, monkeypatch):
    sess = db
    monkeypatch.setattr(audit_mod, "SessionLocal", lambda: sess)
    monkeypatch.setattr(sess, "close", lambda: None)
    u = make_user(db, "a", ["ad.user.view"])
    audit_mod.audit(u, "x.explicit", domain_id=7)
    domain_for(db, u, settings_row.id)
    assert current_domain.get() == settings_row.id
    audit_mod.audit(u, "x.implicit")
    current_domain.set(None)
    audit_mod.audit(u, "x.none")
    rows = {a.action: a.domain_id for a in db.query(AuditLog)}
    assert rows == {"x.explicit": 7, "x.implicit": settings_row.id, "x.none": None}


def test_audit_list_filters_by_domain(client, db, settings_row):
    db.add_all([AuditLog(action="a", domain_id=1), AuditLog(action="b", domain_id=2), AuditLog(action="c")])
    db.commit()
    u = make_user(db, "aud", ["audit.view"])
    app.dependency_overrides[get_current_user] = lambda: u
    got = client.get("/api/v1/audit", params={"domain_id": 2}).json()["items"]
    assert [i["action"] for i in got] == ["b"] and got[0]["domain_id"] == 2
    assert len(client.get("/api/v1/audit").json()["items"]) == 3


def test_validation_status_does_not_touch_the_directory(client, db, settings_row, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("directory must not be opened")

    monkeypatch.setattr("app.api.requests.directory_for", boom)
    u = make_user(db, "val", ["ad.validation.manage"])
    app.dependency_overrides[get_current_user] = lambda: u
    r = client.get("/api/v1/validation/status").json()
    assert r["validated"] is True and r["object_class"] == "inetOrgPerson"


def test_grant_default_permissions_is_additive_and_dry_by_default(db):
    db.add_all([Permission(code=c) for c in ("alert.view", "alert.manage", "sync.view", "monitoring.view", "report.view",
                                             "report.export", "audit.view", "request.view", "supervisor.view")])
    role = Role(name="SOC", permissions=[], description="")
    custom = Role(name="Custom", permissions=[], description="")
    db.add_all([role, custom])
    db.commit()
    plan = grant_default_permissions(db, dry_run=True)
    assert ("SOC", "alert.view") in plan and ("SOC", "alert.manage") in plan
    assert db.get(Role, role.id).permissions == []                      # dry run changed nothing
    grant_default_permissions(db, dry_run=False)
    assert {p.code for p in db.get(Role, role.id).permissions} >= {"alert.view", "alert.manage"}
    assert db.get(Role, custom.id).permissions == []                    # custom roles are never touched
    assert grant_default_permissions(db, dry_run=False) == []           # idempotent


def test_only_the_direct_permission_may_skip_approval(client, db):
    requester = make_user(db, "req", ["ad.import.create", "ad.import.check", "ad.user.create"])
    admin = make_user(db, "adm", ["ad.import.create", "ad.import.check", "ad.user.create", "ad.user.create_direct"])
    body = {"first_name": "A", "last_name": "B", "display_name": "A B"}
    upload = {"data": {"mode": "create"}, "files": {"file": ("a.csv", b"x\n1\n", "text/csv")}}

    app.dependency_overrides[get_current_user] = lambda: requester
    assert client.post("/api/v1/ad/users", json=body).status_code == 403
    assert client.post("/api/v1/imports", **upload).status_code == 409

    app.dependency_overrides[get_current_user] = lambda: admin
    r = client.post("/api/v1/imports", **upload)
    assert r.status_code == 400 and "column" in r.json()["detail"]  # permitted; only the file is wrong

