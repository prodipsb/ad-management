from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.clock import utcnow
from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdWorker, Alert, SecurityEvent
from app.services import alerts as svc
from app.services import worker_queue as q
from tests.conftest import make_user

NOW = datetime(2026, 12, 23, 12, 0, 0)


def ev(rid, eid, minutes_ago=0, **kw):
    t = (NOW - timedelta(minutes=minutes_ago)).isoformat() + "Z"
    return {"record_id": rid, "event_id": eid, "time": t, **kw}


@pytest.fixture()
def dom(db, settings_row):
    settings_row.event_collection = True
    db.commit()
    return settings_row


def alerts_of(db):
    return db.query(Alert).order_by(Alert.id).all()


def test_ingest_is_idempotent_and_rejects_unlisted_events(db, dom):
    batch = [ev(1, 4740, target="bob"), ev(2, 4624, target="bob"), ev(4, 9999)]
    r = svc.ingest(db, dom, "DC01", batch, NOW)
    assert (r["accepted"], r["rejected"]) == (1, 2)          # 4624 (logon success) and 9999 are not on the allow-list
    r = svc.ingest(db, dom, "dc01", [ev(1, 4740, target="bob")], NOW)
    assert (r["accepted"], r["duplicates"]) == (0, 1)        # same record id from the same DC, case-insensitive host
    assert svc.cursor(db, dom.id, "dc01") == 1 and svc.cursor(db, dom.id, "dc02") is None
    bad = svc.ingest(db, dom, "dc01", [{"record_id": "x", "event_id": 4740, "time": "now"}, ev(9, 4740, minutes_ago=-4000)], NOW)
    assert bad["rejected"] == 2                              # unparsable, and from the future


def test_lockout_repeat_fires_at_threshold_and_not_before(db, dom):
    svc.ingest(db, dom, "dc01", [ev(1, 4740, 50, target="Bob"), ev(2, 4740, 30, target="bob")], NOW)
    assert alerts_of(db) == []
    svc.ingest(db, dom, "dc01", [ev(3, 4740, 1, target="BOB")], NOW)
    [a] = alerts_of(db)
    assert a.rule == "lockout_repeat" and a.subject == "bob" and "3 times" in a.detail and a.severity == "medium"


def test_old_events_outside_the_window_do_not_count(db, dom):
    svc.ingest(db, dom, "dc01", [ev(1, 4740, 300, target="bob"), ev(2, 4740, 200, target="bob"), ev(3, 4740, 1, target="bob")], NOW)
    assert alerts_of(db) == []


def test_repeats_refresh_one_alert_and_resolved_ones_reopen(db, dom):
    for i in range(3):
        svc.ingest(db, dom, "dc01", [ev(10 + i, 4740, 3 - i, target="bob")], NOW)
    [a] = alerts_of(db)
    svc.ingest(db, dom, "dc01", [ev(20, 4740, 0, target="bob")], NOW)
    assert db.query(Alert).count() == 1 and db.get(Alert, a.id).occurrences >= 2
    a.status = "resolved"
    db.commit()
    svc.ingest(db, dom, "dc01", [ev(21, 4740, 0, target="bob")], NOW)
    assert db.query(Alert).count() == 2


def test_privileged_group_add_is_high_and_ordinary_groups_are_not(db, dom):
    svc.ingest(db, dom, "dc01", [
        ev(1, 4728, group="VPN Users", target="VPN Users", member_dn="CN=a,DC=x", actor="it"),
        ev(2, 4728, group="Domain Admins", target="Domain Admins", member_dn="CN=eve,OU=Agents,DC=x", actor="mallory"),
        ev(3, 4729, group="Domain Admins", member_dn="CN=eve,OU=Agents,DC=x", actor="mallory")], NOW)  # removal: no alert
    [a] = alerts_of(db)
    assert a.rule == "privileged_group_add" and a.severity == "high" and "CN=eve" in a.detail and "mallory" in a.detail


def test_failed_logon_burst_and_password_spray(db, dom):
    burst = [ev(i, 4625, 5, target="carol", source_ip="10.0.0.9") for i in range(1, 11)]
    svc.ingest(db, dom, "dc01", burst, NOW)
    assert {a.rule for a in alerts_of(db)} == {"failed_logon_burst"}
    spray = [ev(100 + i, 4625, 2, target=f"user{i}", source_ip="10.9.9.9") for i in range(8)]
    svc.ingest(db, dom, "dc01", spray, NOW)
    spray_alert = [a for a in alerts_of(db) if a.rule == "password_spray"]
    assert len(spray_alert) == 1 and spray_alert[0].severity == "high" and spray_alert[0].subject == "10.9.9.9"


def test_unexpected_creator_needs_an_expected_list(db, dom):
    svc.ingest(db, dom, "dc01", [ev(1, 4720, target="genex.x", actor="somebody")], NOW)
    assert alerts_of(db) == []                                # no list configured: rule stays quiet
    dom.alert_expected_actors = "svc-adworker$, svc-admgr"
    db.commit()
    svc.ingest(db, dom, "dc01", [ev(2, 4720, target="genex.a", actor="SVC-ADMGR"), ev(3, 4720, target="genex.b", actor="helpdesk1")], NOW)
    [a] = alerts_of(db)
    assert a.rule == "account_created_unexpected" and a.subject == "genex.b"


def test_bulk_resets_and_deletions(db, dom):
    svc.ingest(db, dom, "dc01", [ev(i, 4724, 3, actor="helpdesk", target=f"u{i}") for i in range(10)] + [ev(50, 4726, 1, target="gone", actor="adm")], NOW)
    assert {a.rule for a in alerts_of(db)} == {"bulk_password_reset", "account_deleted"}


def test_rule_overrides_apply_and_are_validated(db, dom):
    dom.alert_config = {"lockout_repeat": {"threshold": 2}, "account_deleted": {"enabled": False}}
    db.commit()
    svc.ingest(db, dom, "dc01", [ev(1, 4740, 1, target="bob"), ev(2, 4740, 0, target="bob"), ev(3, 4726, 0, target="x")], NOW)
    assert [a.rule for a in alerts_of(db)] == ["lockout_repeat"]
    for bad in ({"nope": {}}, {"lockout_repeat": {"threshold": 0}}, {"lockout_repeat": {"threshold": True}},
                {"account_deleted": {"threshold": 3}}, {"lockout_repeat": {"evil": 1}}, {"lockout_repeat": 5}):
        with pytest.raises(ValueError):
            svc.validate_config(bad)


def test_mail_goes_out_once_for_high_medium_with_recipients(db, dom, monkeypatch):
    sent = []
    monkeypatch.setattr(svc.mailer, "enabled", lambda: True)
    monkeypatch.setattr(svc.mailer, "send", lambda to, subj, body: sent.append((to, subj, body)))
    svc.ingest(db, dom, "dc01", [ev(1, 4728, group="Domain Admins", member_dn="CN=e,DC=x", actor="m")], NOW)
    assert svc.send_pending(db, NOW) == 0 and sent == []      # no recipients yet
    dom.alert_emails = "soc@example.test, lead@example.test"
    db.commit()
    assert svc.send_pending(db, NOW) == 1
    assert [s[0] for s in sent] == ["soc@example.test", "lead@example.test"] and "high" in sent[0][1]
    assert svc.send_pending(db, NOW) == 0                     # never mailed twice
    assert len(sent) == 2


def test_mail_failure_is_retried_then_given_up(db, dom, monkeypatch):
    dom.alert_emails = "soc@example.test"
    db.commit()
    monkeypatch.setattr(svc.mailer, "enabled", lambda: True)

    def boom(*a):
        raise svc.mailer.MailError("down")

    monkeypatch.setattr(svc.mailer, "send", boom)
    svc.ingest(db, dom, "dc01", [ev(1, 4726, 0, target="x", actor="a")], NOW)
    for _ in range(8):
        svc.send_pending(db, NOW)
    a = alerts_of(db)[0]
    assert a.notified_at is None and a.notify_attempts == svc.MAX_NOTIFY_ATTEMPTS


def test_old_alerts_are_not_mailed_when_recipients_appear_later(db, dom, monkeypatch):
    sent = []
    monkeypatch.setattr(svc.mailer, "enabled", lambda: True)
    monkeypatch.setattr(svc.mailer, "send", lambda *a: sent.append(a))
    svc.ingest(db, dom, "dc01", [ev(1, 4726, 0, target="x", actor="a")], NOW)
    dom.alert_emails = "soc@example.test"
    db.commit()
    assert svc.send_pending(db, NOW + timedelta(days=3)) == 0 and sent == []


def mk_worker(db, **kw):
    token, digest, hint = q.new_token()
    w = AdWorker(name="w1", domain_id=1, token_hash=digest, token_hint=hint, last_seen_at=NOW, **kw)
    db.add(w)
    db.commit()
    return w


def test_collector_health_alerts_and_auto_resolves(db, dom):
    w = mk_worker(db)
    assert svc.check_collectors(db, NOW) == 1                 # online but never polled
    w.events_polled_at, w.events_error = NOW, "Access is denied reading the Security log on dc01"
    db.commit()
    assert svc.check_collectors(db, NOW) == 1                 # now an error alert; the stall alert cleared
    assert {a.rule: a.status for a in alerts_of(db)} == {"collector_stalled": "resolved", "collector_error": "open"}
    w.events_error = ""
    db.commit()
    svc.check_collectors(db, NOW)
    assert all(a.status == "resolved" for a in alerts_of(db))
    dom.event_collection = False
    w.events_polled_at = NOW - timedelta(hours=3)
    db.commit()
    assert svc.check_collectors(db, NOW) == 0                 # collection off: silence is expected


# ------------------------------------------------------------------ HTTP
@pytest.fixture()
def client(db, dom):
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    yield c
    app.dependency_overrides.clear()


def bearer(db):
    token, digest, hint = q.new_token()
    db.add(AdWorker(name="ew", domain_id=1, token_hash=digest, token_hint=hint))
    db.commit()
    return {"Authorization": f"Bearer {token}"}


def test_worker_event_endpoints(client, db, dom):
    h = bearer(db)
    assert client.get("/api/v1/worker/events/cursor", params={"source_host": "dc01"}).status_code == 401
    assert client.get("/api/v1/worker/events/cursor", params={"source_host": "DC01"}, headers=h).json() == {"record_id": None, "occurred_at": None}
    body = {"source_host": "DC01", "events": [{"record_id": 5, "event_id": 4740, "time": "2026-12-23T11:59:00Z", "target": "bob"}]}
    r = client.post("/api/v1/worker/events", json=body, headers={**h, "x-csrf-token": ""}).json()
    assert r["accepted"] == 1 and r["collecting"] is True
    assert client.get("/api/v1/worker/events/cursor", params={"source_host": "dc01"}, headers=h).json() == {"record_id": 5, "occurred_at": "2026-12-23T11:59:00Z"}
    assert client.post("/api/v1/worker/events", json={"source_host": "dc01", "events": [{"record_id": 1}]}, headers=h).status_code == 422
    assert client.post("/api/v1/worker/events", json={"source_host": "dc01", "events": [{}] * 501}, headers=h).status_code == 422
    # the heartbeat of the collector is recorded even for an empty batch, and an error is kept
    client.post("/api/v1/worker/events", json={"source_host": "dc01", "events": [], "error": "denied"}, headers=h)
    w = db.query(AdWorker).one()
    assert w.events_polled_at is not None and w.events_error == "denied"
    dom.event_collection = False
    db.commit()
    off = client.post("/api/v1/worker/events", json=body, headers=h).json()
    assert off["collecting"] is False and off["accepted"] == 0
    hb = client.post("/api/v1/worker/heartbeat", json={}, headers=h).json()
    assert hb["event_collection"] is False and 4740 in hb["event_ids"] and 4624 not in hb["event_ids"]


def test_alert_api_permissions_and_flow(client, db, dom):
    svc.ingest(db, dom, "dc01", [ev(1, 4728, 0, group="Domain Admins", member_dn="CN=e,DC=x", actor="m")], utcnow())
    viewer = make_user(db, "viewer", ["alert.view"])
    mgr = make_user(db, "mgr", ["alert.view", "alert.manage"])
    nobody = make_user(db, "nobody", ["ad.user.view"])
    app.dependency_overrides[get_current_user] = lambda: nobody
    assert client.get("/api/v1/alerts").status_code == 403
    app.dependency_overrides[get_current_user] = lambda: viewer
    r = client.get("/api/v1/alerts").json()
    assert r["counts"] == {"high": 1} and len(r["alerts"]) == 1
    aid = r["alerts"][0]["id"]
    assert client.post(f"/api/v1/alerts/{aid}/acknowledge", json={}).status_code == 403
    assert client.put("/api/v1/alerts/config", json={"event_collection": False}).status_code == 403
    assert client.get("/api/v1/alerts/events").json()[0]["label"] == "Added to global group"
    app.dependency_overrides[get_current_user] = lambda: mgr
    assert client.post(f"/api/v1/alerts/{aid}/acknowledge", json={"note": "looking"}).json()["status"] == "acknowledged"
    assert client.post(f"/api/v1/alerts/{aid}/resolve", json={}).json()["handled_by"] == "mgr"
    assert client.post(f"/api/v1/alerts/{aid}/resolve", json={}).status_code == 409
    assert client.post("/api/v1/alerts/9999/resolve", json={}).status_code == 404
    assert client.get("/api/v1/alerts").json()["alerts"] == []
    assert len(client.get("/api/v1/alerts", params={"status": "resolved"}).json()["alerts"]) == 1


def test_config_validation(client, db, dom):
    mgr = make_user(db, "mgr", ["alert.view", "alert.manage"])
    app.dependency_overrides[get_current_user] = lambda: mgr
    assert client.put("/api/v1/alerts/config", json={"alert_emails": "not-an-address"}).status_code == 422
    assert client.put("/api/v1/alerts/config", json={"rules": {"lockout_repeat": {"threshold": 5000}}}).status_code == 422
    r = client.put("/api/v1/alerts/config", json={"alert_emails": "a@x.test; b@x.test", "event_collection": True,
                                                  "rules": {"lockout_repeat": {"threshold": 5}}}).json()
    assert r["alert_emails"] == "a@x.test, b@x.test" and r["rules"]["lockout_repeat"]["threshold"] == 5
    assert r["rules"]["lockout_repeat"]["default"]["threshold"] == 3


def test_domain_isolation(client, db, dom):
    from app.models import AdSettings

    other = AdSettings(name="Other", mode="ldap")
    db.add(other)
    db.commit()
    db.add(Alert(domain_id=other.id, rule="account_deleted", severity="medium", title="t", fingerprint="o:1",
                 first_seen_at=NOW, last_seen_at=NOW))
    db.commit()
    aid = db.query(Alert).one().id
    u = make_user(db, "mgr", ["alert.view", "alert.manage"], domains=[dom])
    app.dependency_overrides[get_current_user] = lambda: u
    assert client.post(f"/api/v1/alerts/{aid}/resolve", json={}).status_code == 404
    assert client.get("/api/v1/alerts", params={"domain_id": other.id}).status_code == 404
