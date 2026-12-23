from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdJob, AdSettings, AdWorker
from app.services import worker_queue as q
from app.services.ad.base import AdUser, DirectoryError, NewUser
from app.services.ad.worker_dir import WorkerDirectory
from tests.conftest import FakeAd, make_user


@pytest.fixture()
def sf(db):
    return sessionmaker(bind=db.get_bind(), autoflush=False, expire_on_commit=False)


@pytest.fixture()
def client(db, settings_row, sf, monkeypatch, no_side_effects):
    monkeypatch.setattr("app.api.worker_api.SessionLocal", sf)
    monkeypatch.setattr("app.api.worker_api.LONG_POLL_SECONDS", 0)
    monkeypatch.setattr("app.api.worker_api.audit", lambda *a, **k: log.append((a, k)))
    log = []
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)  # no CSRF cookie on purpose: worker calls carry a bearer token only
    c.audit = log
    c.secrets = no_side_effects.secrets
    yield c
    app.dependency_overrides.clear()


def mk_worker(db, domain_id=1, name="w1", active=True):
    token, digest, hint = q.new_token()
    w = AdWorker(name=name, domain_id=domain_id, token_hash=digest, token_hint=hint, is_active=active,
                 last_seen_at=datetime.utcnow())
    db.add(w)
    db.commit()
    return w, token


def run(db, w, job_id, ok=True, result=None, error=None):
    """What a well-behaved worker does after claiming: acknowledge, then report."""
    assert q.ack(db, w, job_id)
    return q.complete(db, w, job_id, ok, result if ok else None, error)


def auth(t):
    return {"Authorization": f"Bearer {t}"}


NEW = NewUser(ou_dn=FakeAd.OU, cn="Emp One", sam="genex.emp1", upn="e@example.test", display_name="Emp One",
              given_name="Emp", sn="One", password="Sup3r-Secret-pw!")


# ------------------------------------------------------------------ queue
def test_claim_is_exclusive_and_oldest_first(db, settings_row):
    w1, _ = mk_worker(db, name="a")
    w2, _ = mk_worker(db, name="b")
    j1 = q.enqueue(db, 1, "unlock", {"guid": "g1"})
    j2 = q.enqueue(db, 1, "unlock", {"guid": "g2"})
    assert q.claim(db, w1)[0].id == j1
    assert q.claim(db, w2)[0].id == j2
    assert q.claim(db, w1) is None


def test_claim_loses_the_race_cleanly(db, settings_row, monkeypatch):
    """Another worker takes the job between the SELECT and the UPDATE: the loser gets nothing, not a duplicate."""
    w1, _ = mk_worker(db, name="a")
    w2, _ = mk_worker(db, name="b")
    j = q.enqueue(db, 1, "unlock", {"guid": "g"})
    real = db.scalars

    def racing(stmt, *a, **k):
        res = real(stmt, *a, **k).all()
        monkeypatch.setattr(db, "scalars", real)
        q.claim(db, w2)  # w2 wins after w1 has looked
        return type("R", (), {"all": lambda self: res})()

    monkeypatch.setattr(db, "scalars", racing)
    assert q.claim(db, w1) is None
    assert db.get(AdJob, j).claimed_by == w2.id


def test_secret_never_in_payload_and_read_once(db, settings_row, no_side_effects):
    w, _ = mk_worker(db)
    with pytest.raises(ValueError):
        q.enqueue(db, 1, "reset_password", {"guid": "g", "password": "x"}, secret="x")
    with pytest.raises(ValueError):
        q.enqueue(db, 1, "reset_password", {"guid": "g"})            # secret operation without secret
    with pytest.raises(ValueError):
        q.enqueue(db, 1, "unlock", {"guid": "g"}, secret="x")         # secret on a non-secret operation
    with pytest.raises(ValueError):
        q.enqueue(db, 1, "drop_everything", {})
    jid = q.enqueue(db, 1, "reset_password", {"guid": "g", "must_change": True}, secret="pw-123")
    assert "pw-123" not in str(db.get(AdJob, jid).payload)
    job, pw = q.claim(db, w)
    assert pw == "pw-123" and no_side_effects.secrets != {}  # still parked: the claim is only a lease
    assert job.payload == {"guid": "g", "must_change": True}
    assert q.ack(db, w, jid) and no_side_effects.secrets == {}  # gone once the worker confirmed receipt


def test_only_the_claimer_can_complete_and_only_once(db, settings_row):
    a, _ = mk_worker(db, name="a")
    b, _ = mk_worker(db, name="b")
    j = q.enqueue(db, 1, "unlock", {"guid": "g"})
    assert q.complete(db, a, j, True, {}, None) is False  # not claimed yet
    q.claim(db, a)
    assert q.complete(db, a, j, True, {}, None) is False  # claimed but never acknowledged
    assert q.ack(db, b, j) is False                        # someone else's
    assert q.ack(db, a, j) is True and q.ack(db, a, j) is False
    assert q.complete(db, b, j, True, {}, None) is False
    assert q.complete(db, a, j, True, {"x": 1}, None) is True
    assert q.complete(db, a, j, False, None, "late") is False
    assert db.get(AdJob, j).status == "done"


def test_expire_only_when_not_running(db, settings_row, no_side_effects):
    w, _ = mk_worker(db)
    j1 = q.enqueue(db, 1, "reset_password", {"guid": "g", "must_change": True}, secret="pw")
    assert q.expire_if_unclaimed(db, j1) is True and no_side_effects.secrets == {}  # password dropped
    j2 = q.enqueue(db, 1, "unlock", {"guid": "g"})
    q.claim(db, w)
    assert q.expire_if_unclaimed(db, j2) is True      # leased but never acknowledged: it never ran
    j3 = q.enqueue(db, 1, "unlock", {"guid": "g"})
    q.claim(db, w)
    q.ack(db, w, j3)
    assert q.expire_if_unclaimed(db, j3) is False     # acknowledged: it may be running


def test_a_lost_claim_goes_back_to_the_queue_with_its_password(db, settings_row, no_side_effects):
    """The first worker's response never arrived (crash / dropped connection): nobody acknowledged, so the job is
    handed out again, password included, and the dead worker can no longer act on it."""
    a, _ = mk_worker(db, name="a")
    b, _ = mk_worker(db, name="b")
    j = q.enqueue(db, 1, "reset_password", {"guid": "g", "must_change": True}, secret="pw-1")
    assert q.claim(db, a)[0].id == j
    assert q.claim(db, b) is None                       # still leased to a
    db.query(AdJob).update({"claimed_at": datetime.utcnow() - timedelta(seconds=30)})
    db.commit()
    job, pw = q.claim(db, b)
    assert job.id == j and pw == "pw-1" and job.claimed_by == b.id
    assert q.ack(db, a, j) is False                     # a is too late
    assert q.ack(db, b, j) is True


def test_ack_window_closes(db, settings_row):
    w, _ = mk_worker(db)
    j = q.enqueue(db, 1, "unlock", {"guid": "g"})
    q.claim(db, w)
    db.query(AdJob).update({"claimed_at": datetime.utcnow() - timedelta(seconds=120)})
    db.commit()
    assert q.ack(db, w, j) is False


def test_jobs_are_isolated_per_domain(db, settings_row):
    other = AdSettings(name="Other", mode="ldap")
    db.add(other)
    db.commit()
    w, _ = mk_worker(db, domain_id=other.id)
    q.enqueue(db, 1, "unlock", {"guid": "g"})
    assert q.claim(db, w) is None


# ------------------------------------------------------------------ HTTP
def test_worker_endpoints_need_a_valid_token(client, db, settings_row):
    w, tok = mk_worker(db)
    assert client.post("/api/v1/worker/heartbeat", json={}).status_code == 401
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth("adw_nope")).status_code == 401
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(tok[:-1])).status_code == 401
    assert client.post("/api/v1/worker/heartbeat", json={"version": "1"}, headers=auth(tok)).status_code == 200
    w.is_active = False
    db.commit()
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(tok)).status_code == 401
    assert any(a[1] == "worker.auth_failed" for a, _ in client.audit)


def test_disabled_domain_stops_the_worker(client, db, settings_row):
    _, tok = mk_worker(db)
    settings_row.is_active = False
    db.commit()
    assert client.post("/api/v1/worker/claim", headers=auth(tok)).status_code == 409


def test_claim_result_roundtrip(client, db, settings_row):
    w, tok = mk_worker(db)
    assert client.post("/api/v1/worker/claim", headers=auth(tok)).json() == {"job": None}
    jid = q.enqueue(db, 1, "reset_password", {"guid": "g", "must_change": True}, secret="pw-xyz")
    job = client.post("/api/v1/worker/claim", headers=auth(tok)).json()["job"]
    assert job["id"] == jid and job["op"] == "reset_password" and job["password"] == "pw-xyz"
    assert client.post("/api/v1/worker/claim", headers=auth(tok)).json() == {"job": None}
    assert client.post(f"/api/v1/worker/jobs/{jid}/result", json={"ok": True}, headers=auth(tok)).status_code == 409  # no ack yet
    assert client.post(f"/api/v1/worker/jobs/{jid}/ack", headers=auth(tok)).status_code == 200
    assert client.post(f"/api/v1/worker/jobs/{jid}/ack", headers=auth(tok)).status_code == 409
    r = client.post(f"/api/v1/worker/jobs/{jid}/result", json={"ok": True, "result": {}}, headers=auth(tok))
    assert r.status_code == 200
    assert client.post(f"/api/v1/worker/jobs/{jid}/result", json={"ok": True}, headers=auth(tok)).status_code == 409
    entry = [k for a, k in client.audit if a[1] == "worker.ad.reset_password"]
    assert entry and "pw-xyz" not in str(client.audit)


def test_other_workers_cannot_report_my_job(client, db, settings_row):
    _, t1 = mk_worker(db, name="a")
    _, t2 = mk_worker(db, name="b")
    jid = q.enqueue(db, 1, "unlock", {"guid": "g"})
    assert client.post("/api/v1/worker/claim", headers=auth(t1)).json()["job"]["id"] == jid
    assert client.post(f"/api/v1/worker/jobs/{jid}/ack", headers=auth(t2)).status_code == 409
    assert client.post(f"/api/v1/worker/jobs/{jid}/ack", headers=auth(t1)).status_code == 200
    assert client.post(f"/api/v1/worker/jobs/{jid}/result", json={"ok": True}, headers=auth(t2)).status_code == 404
    assert client.post("/api/v1/worker/jobs/99999/result", json={"ok": True}, headers=auth(t2)).status_code == 404


def test_create_result_must_carry_a_dn(client, db, settings_row):
    _, tok = mk_worker(db)
    jid = q.enqueue(db, 1, "create_user", {"sam": "genex.a"}, secret="pw")
    client.post("/api/v1/worker/claim", headers=auth(tok))
    client.post(f"/api/v1/worker/jobs/{jid}/ack", headers=auth(tok))
    assert client.post(f"/api/v1/worker/jobs/{jid}/result", json={"ok": True, "result": {}},
                       headers=auth(tok)).status_code == 422


def test_secret_gone_fails_job_instead_of_running_blind(client, db, settings_row, no_side_effects):
    _, tok = mk_worker(db)
    jid = q.enqueue(db, 1, "reset_password", {"guid": "g", "must_change": True}, secret="pw")
    no_side_effects.secrets.clear()  # expired in Redis
    assert client.post("/api/v1/worker/claim", headers=auth(tok)).json() == {"job": None}
    assert db.get(AdJob, jid).status == "failed"


def test_worker_calls_do_not_need_csrf_but_user_calls_still_do(client, db, settings_row):
    _, tok = mk_worker(db)
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(tok)).status_code == 200
    assert client.post("/api/v1/admin/workers", json={"name": "x1"}).status_code == 403  # CSRF still enforced


# ------------------------------------------------------------------ admin
def test_admin_manages_workers_and_token_is_shown_once(client, db, settings_row):
    client.cookies.set("csrf_token", "t")
    client.headers["x-csrf-token"] = "t"
    adm = make_user(db, "adm", ["worker.manage"])
    app.dependency_overrides[get_current_user] = lambda: adm
    r = client.post("/api/v1/admin/workers", json={"name": "dc01-worker"})
    assert r.status_code == 201
    tok = r.json()["token"]
    assert tok.startswith("adw_")
    stored = db.query(AdWorker).one()
    assert tok not in (stored.token_hash, stored.token_hint) and len(stored.token_hash) == 64
    assert "token" not in client.get("/api/v1/admin/workers").json()["workers"][0]
    assert client.post("/api/v1/admin/workers", json={"name": "dc01-worker"}).status_code == 409
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(tok)).status_code == 200
    new = client.post(f"/api/v1/admin/workers/{stored.id}/rotate").json()["token"]
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(tok)).status_code == 401
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(new)).status_code == 200
    assert client.patch(f"/api/v1/admin/workers/{stored.id}", json={"is_active": False}).status_code == 200
    assert client.post("/api/v1/worker/heartbeat", json={}, headers=auth(new)).status_code == 401


def test_admin_endpoints_need_the_permission(client, db, settings_row):
    client.cookies.set("csrf_token", "t")
    client.headers["x-csrf-token"] = "t"
    u = make_user(db, "nobody", ["ad.user.view"])
    app.dependency_overrides[get_current_user] = lambda: u
    assert client.get("/api/v1/admin/workers").status_code == 403
    assert client.post("/api/v1/admin/workers", json={"name": "abc"}).status_code == 403
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "worker"}).status_code == 403


def test_write_mode_switch_needs_a_live_worker(client, db, settings_row):
    client.cookies.set("csrf_token", "t")
    client.headers["x-csrf-token"] = "t"
    adm = make_user(db, "adm", ["worker.manage"])
    app.dependency_overrides[get_current_user] = lambda: adm
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "worker"}).status_code == 409
    w, _ = mk_worker(db)
    w.last_seen_at = datetime.utcnow() - timedelta(minutes=30)  # stale heartbeat
    db.commit()
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "worker"}).status_code == 409
    w.last_seen_at = datetime.utcnow()
    db.commit()
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "worker"}).status_code == 200
    assert client.delete(f"/api/v1/admin/workers/{w.id}").status_code == 409  # last worker of a worker-mode domain
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "ldap"}).status_code == 200
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "bogus"}).status_code == 422


def test_mock_domain_cannot_use_a_worker(client, db, settings_row):
    client.cookies.set("csrf_token", "t")
    client.headers["x-csrf-token"] = "t"
    settings_row.mode = "mock"
    db.commit()
    mk_worker(db)
    adm = make_user(db, "adm", ["worker.manage"])
    app.dependency_overrides[get_current_user] = lambda: adm
    assert client.put("/api/v1/admin/workers/mode", json={"write_mode": "worker"}).status_code == 409


# ------------------------------------------------------------------ WorkerDirectory
class Reader:
    def __init__(self):
        self.found: dict[str, AdUser] = {}
        self.closed = False

    def find_by_sam(self, sam):
        return self.found.get(sam.lower())

    def inspect_user(self, sam):
        return None

    def search_users(self, q, limit=50):
        return ["from-reader"]

    def close(self):
        self.closed = True


def make_dir(db, sf, worker_acts, timeout=5.0):
    """`worker_acts(db)` runs on each wait tick, standing in for the Windows worker."""
    return WorkerDirectory(1, Reader(), timeout=timeout, session_factory=sf, wait=lambda s: worker_acts(db))


def test_writes_become_jobs_and_wait_for_the_result(db, sf, settings_row, no_side_effects):
    w, _ = mk_worker(db)
    seen = {}

    def act(db):
        got = q.claim(db, w)
        if got:
            job, pw = got
            seen.update(op=job.op, payload=job.payload, pw=pw)
            q.ack(db, w, job.id)
            q.complete(db, w, job.id, True, {"dn": f"CN=Emp One,{FakeAd.OU}", "guid": "g-1",
                                             "inspection": {"object_classes": ["top", "inetOrgPerson"]}}, None)

    d = make_dir(db, sf, act)
    dn = d.create_user(NEW)
    assert dn == f"CN=Emp One,{FakeAd.OU}"
    assert seen["op"] == "create_user" and seen["pw"] == "Sup3r-Secret-pw!"
    assert "password" not in seen["payload"] and seen["payload"]["object_class"] == "inetOrgPerson"
    assert "Sup3r-Secret-pw!" not in str([j.payload for j in db.query(AdJob)])
    # right after creation a lagging DC may not show the account yet: the worker's own report fills in
    assert d.find_by_sam("GENEX.emp1").dn == dn
    assert d.inspect_user("genex.emp1")["object_classes"] == ["top", "inetOrgPerson"]
    assert d.search_users("x") == ["from-reader"]  # reads still go to LDAP


def test_failure_from_the_worker_is_raised(db, sf, settings_row):
    w, _ = mk_worker(db)

    def act(db):
        got = q.claim(db, w)
        if got:
            q.ack(db, w, got[0].id)
            q.complete(db, w, got[0].id, False, None, "Insufficient access rights")

    with pytest.raises(DirectoryError, match="Insufficient access"):
        make_dir(db, sf, act).unlock("g")


def test_no_online_worker_means_nothing_is_queued(db, sf, settings_row):
    w, _ = mk_worker(db)
    w.last_seen_at = None
    db.commit()
    with pytest.raises(DirectoryError, match="No AD worker is online"):
        make_dir(db, sf, lambda db: None).unlock("g")
    assert db.query(AdJob).count() == 0


def test_timeout_unclaimed_is_safe_claimed_is_flagged_unknown(db, sf, settings_row, no_side_effects):
    mk_worker(db)
    with pytest.raises(DirectoryError, match="nothing was changed"):
        make_dir(db, sf, lambda db: None, timeout=1.0).reset_password("g", "pw", True)
    assert no_side_effects.secrets == {} and db.query(AdJob).one().status == "expired"

    w, _ = mk_worker(db, name="w2")
    def acks_then_hangs(db):
        got = q.claim(db, w)
        if got:
            q.ack(db, w, got[0].id)

    with pytest.raises(DirectoryError, match="outcome is unknown"):
        make_dir(db, sf, acks_then_hangs, timeout=1.0).unlock("g2")

    with pytest.raises(DirectoryError, match="nothing was changed"):  # leased but never acknowledged: safe
        make_dir(db, sf, lambda db: q.claim(db, w), timeout=1.0).unlock("g3")


def test_a_disconnected_poll_never_claims_a_job(db, settings_row, sf, monkeypatch):
    import asyncio

    from app.api import worker_api

    w, _ = mk_worker(db)
    jid = q.enqueue(db, 1, "unlock", {"guid": "g"})
    monkeypatch.setattr(worker_api, "SessionLocal", sf)

    class Gone:
        async def is_disconnected(self):
            return True

    assert asyncio.run(worker_api.claim(Gone(), w)) == {"job": None}
    assert db.get(AdJob, jid).status == "queued"
