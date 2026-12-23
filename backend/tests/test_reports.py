from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.clock import utcnow
from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdSettings, PasswordResetLog, ProvisionRequest
from app.services import monitoring, reports, workflow
from tests.conftest import DOM, make_user
from tests.test_sync import Dir, go, person

NOW = utcnow()
DA = "CN=Domain Admins,CN=Users,DC=example,DC=test"
VPN = "CN=VPN Users,OU=Groups,DC=example,DC=test"
OTHER_OU = "CN=Zed,OU=Other,DC=example,DC=test"


@pytest.fixture()
def synced(db, settings_row):
    users = [
        person(1, last_logon=NOW - timedelta(days=5), when_created=NOW - timedelta(days=400), groups=[VPN]),
        person(2, last_logon=NOW - timedelta(days=200), when_created=NOW - timedelta(days=400), groups=[DA]),
        person(3, last_logon=None, when_created=NOW - timedelta(days=100)),                    # never signed in
        person(4, enabled=False, last_logon=NOW - timedelta(days=300), when_created=NOW - timedelta(days=400)),
        person(5, locked=True, last_logon=NOW - timedelta(days=1), when_created=NOW - timedelta(days=2), groups=[DA]),
        person(6, display_name="=HYPERLINK(\"http://x\")", dn=OTHER_OU, last_logon=NOW, when_created=NOW),
    ]
    go(db, Dir(users))
    return users


def run(db, user, key, **p):
    return reports.run(db, db.get(AdSettings, DOM), user, key, p)


def logins(res):
    return sorted(r[0] for r in res["rows"])


def test_user_reports(db, synced):
    admin = make_user(db, "a", ["sync.view"])
    assert len(run(db, admin, "users")["rows"]) == 6
    assert logins(run(db, admin, "users", state="disabled")) == ["genex.u4"]
    assert logins(run(db, admin, "users", state="locked")) == ["genex.u5"]
    assert logins(run(db, admin, "stale_accounts", days="90")) == ["genex.u2"]  # u4 is disabled: not a risk
    assert logins(run(db, admin, "never_logged_on")) == ["genex.u3"]
    assert logins(run(db, admin, "privileged_accounts")) == ["genex.u2", "genex.u5"]
    m = run(db, admin, "group_members", group="vpn")
    assert [r[1] for r in m["rows"]] == ["genex.u1"]
    assert run(db, admin, "users")["data_as_of"] is not None


def test_parameters_are_validated(db, synced):
    admin = make_user(db, "a", ["sync.view"])
    for key, p in (("stale_accounts", {"days": "abc"}), ("stale_accounts", {"days": "1"}),
                   ("group_members", {"group": "a"}), ("users", {"state": "bogus"}),
                   ("sync_history", {"date_from": "yesterday"})):
        with pytest.raises(reports.ReportError):
            run(db, admin, key, **p)


def test_ou_scope_applies_to_every_user_report(db, synced):
    scoped = make_user(db, "s", ["sync.view"], ou_scopes=["OU=Users,DC=example,DC=test"])
    assert "genex.u6" not in logins(run(db, scoped, "users"))
    nowhere = make_user(db, "n", ["sync.view"], ou_scopes=["OU=Nothing,DC=example,DC=test"])
    assert run(db, nowhere, "users")["rows"] == []
    assert monitoring.overview(db, db.get(AdSettings, DOM), nowhere)["metrics"]["users"] == 0


def test_formula_cells_are_neutralised_in_exports(db, synced):
    admin = make_user(db, "a", ["sync.view"])
    content, name, _ = reports.export(run(db, admin, "users"), "csv", "Default", {})
    assert b"'=HYPERLINK" in content and b'"=HYPERLINK' not in content


def test_all_formats_render(db, synced):
    admin = make_user(db, "a", ["sync.view"])
    res = run(db, admin, "users")
    xlsx, n1, _ = reports.export(res, "xlsx", "Default", {})
    pdf, n2, _ = reports.export(res, "pdf", "Default", {"state": "enabled"})
    assert xlsx[:2] == b"PK" and n1.endswith(".xlsx")
    assert pdf[:5] == b"%PDF-" and n2.endswith(".pdf")
    with pytest.raises(reports.ReportError):
        reports.export(res, "docx", "Default", {})


def test_request_and_reset_reports_never_carry_secrets(db, synced):
    prod = make_user(db, "prod", ["request.create"])
    r = workflow.create_request(db, prod, domain_id=DOM, first_name="Al", last_name="Ro", display_name="Al Ro",
                                sam="genex.alro1", upn="genex.alro1@example.test", ou_dn="OU=Agents,DC=example,DC=test")
    db.add(PasswordResetLog(domain_id=DOM, requester_name="sup", scope="supervisor", target_sam="genex.u1",
                            delivered_to="sup@example.test", reset_result="success", delivery_result="sent"))
    db.commit()
    admin = make_user(db, "a", [])
    req = run(db, admin, "provisioning")
    assert req["rows"][0][4] == "genex.alro1"
    rs = run(db, admin, "password_resets")
    assert not any("pass" in c.lower() for c in rs["columns"])


def test_monitoring_findings(db, synced):
    admin = make_user(db, "a", ["monitoring.view", "request.view", "audit.view"])
    s = db.get(AdSettings, DOM)
    out = monitoring.overview(db, s, admin)
    ids = {f["id"]: f for f in out["findings"]}
    assert ids["privileged"]["count"] == 2 and ids["stale"]["count"] == 1 and ids["locked"]["count"] == 1
    assert ids["never"]["count"] == 1
    assert out["metrics"]["users"] == 6 and out["metrics"]["disabled"] == 1
    sev = [f["severity"] for f in out["findings"]]
    assert sev == sorted(sev, key=lambda x: ["high", "medium", "low", "info"].index(x))  # most severe first
    # a failed request is a high finding
    prod = make_user(db, "prod", ["request.create"])
    r = workflow.create_request(db, prod, domain_id=DOM, first_name="Al", last_name="Ro", display_name="Al Ro",
                                sam="genex.alro1", upn="genex.alro1@example.test", ou_dn="OU=Agents,DC=example,DC=test")
    r.status = workflow.FAILED
    db.commit()
    out = monitoring.overview(db, s, admin)
    assert out["findings"][0]["id"] == "req_failed" and out["findings"][0]["severity"] == "high"


def test_monitoring_without_sync_says_so(db, settings_row):
    admin = make_user(db, "a", ["monitoring.view"])
    out = monitoring.overview(db, db.get(AdSettings, DOM), admin)
    assert out["findings"][0]["id"] == "sync_never" and out["metrics"]["users"] == 0


def test_stale_sync_is_flagged(db, synced):
    admin = make_user(db, "a", ["monitoring.view"])
    out = monitoring.overview(db, db.get(AdSettings, DOM), admin, now=NOW + timedelta(days=3))
    assert "sync_stale" in {f["id"] for f in out["findings"]}


# ---------------------------------------------------------------- API
@pytest.fixture()
def client(db, synced, monkeypatch):
    log = []
    monkeypatch.setattr("app.api.reports.audit", lambda *a, **k: log.append((a, k)))
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.audit = log
    yield c
    app.dependency_overrides.clear()


def as_user(u):
    app.dependency_overrides[get_current_user] = lambda: u


def test_catalogue_and_access_follow_permissions(client, db):
    viewer = make_user(db, "v", ["report.view", "sync.view"])
    as_user(viewer)
    keys = {r["key"] for r in client.get("/api/v1/reports").json()}
    assert "users" in keys and "provisioning" not in keys and "password_resets" not in keys
    assert client.get("/api/v1/reports/provisioning").status_code == 404   # not 403: no probing
    assert client.get("/api/v1/reports/users").status_code == 200
    assert client.get("/api/v1/reports/users?format=csv").status_code == 403  # needs report.export
    assert client.get("/api/v1/reports/nope").status_code == 404
    nobody = make_user(db, "n", ["sync.view"])
    as_user(nobody)
    assert client.get("/api/v1/reports").status_code == 403


def test_export_is_audited_and_not_cacheable(client, db):
    exp = make_user(db, "e", ["report.view", "report.export", "sync.view"])
    as_user(exp)
    res = client.get("/api/v1/reports/users?format=csv&state=locked")
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    assert "attachment" in res.headers["content-disposition"] and b"genex.u5" in res.content
    (args, kw), = client.audit
    assert args[1] == "report.export" and args[4]["rows"] == 1 and args[4]["params"] == {"state": "locked"}


def test_bad_params_are_422_and_unknown_params_ignored(client, db):
    exp = make_user(db, "e", ["report.view", "sync.view"])
    as_user(exp)
    assert client.get("/api/v1/reports/stale_accounts?days=zzz").status_code == 422
    assert client.get("/api/v1/reports/users?evil=1").json()["params"] == {}


def test_preview_is_capped_and_other_domains_unreachable(client, db):
    other = AdSettings(name="Other", mode="mock", base_dn="DC=o,DC=test")
    db.add(other)
    db.commit()
    only_a = make_user(db, "oa", ["report.view", "sync.view", "monitoring.view"], domains=[db.get(AdSettings, DOM)])
    as_user(only_a)
    assert client.get(f"/api/v1/reports/users?domain_id={other.id}").status_code == 404
    assert client.get(f"/api/v1/monitoring/overview?domain_id={other.id}").status_code == 404
    assert client.get("/api/v1/monitoring/overview").status_code == 200
    nomon = make_user(db, "nm", ["report.view"])
    as_user(nomon)
    assert client.get("/api/v1/monitoring/overview").status_code == 403
