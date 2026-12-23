from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.clock import utcnow
from app.core.deps import get_current_user
from app.db import get_db
from app.main import app
from app.models import AdSettings, DirectoryGroup, DirectoryUser, SyncRun
from app.services import sync
from app.services.ad.base import AdUser, DirectoryError
from app.services.workflow import WorkflowError
from tests.conftest import DOM, make_user

OU = "OU=Users,DC=example,DC=test"
GRP = "CN=VPN Users,OU=Groups,DC=example,DC=test"


def person(n, **kw):
    base = dict(guid=f"00000000-0000-0000-0000-{n:012d}", sam=f"genex.u{n}", display_name=f"User {n}",
                dn=f"CN=User {n},{OU}", mail=f"u{n}@example.test", enabled=True)
    base.update(kw)
    return AdUser(**base)


class Dir:
    def __init__(self, users, groups=None):
        self.users, self.groups = users, groups if groups is not None else [{"name": "VPN Users", "dn": GRP}]
        self.fail = None

    def all_users(self):
        if self.fail:
            raise DirectoryError(self.fail)
        return list(self.users)

    def all_groups(self):
        return list(self.groups)


def go(db, d, force=False):
    run = sync.start_run(db, DOM, "manual", "tester", force)
    return sync.run_sync(db, d, run)


def test_first_run_adds_everything(db, settings_row):
    r = go(db, Dir([person(i) for i in range(1, 4)]))
    assert (r.status, r.users_seen, r.users_added, r.groups_added) == ("success", 3, 3, 1)
    assert db.query(DirectoryUser).count() == 3 and db.query(DirectoryGroup).count() == 1


def test_unchanged_directory_is_a_quiet_run(db, settings_row):
    users = [person(i) for i in range(1, 4)]
    go(db, Dir(users))
    r = go(db, Dir(users))
    assert (r.users_added, r.users_changed, r.users_removed, r.changes_total) == (0, 0, 0, 0)


def test_status_group_and_move_changes_are_recorded(db, settings_row):
    users = [person(i, groups=[]) for i in range(1, 4)]
    go(db, Dir(users))
    users[0].enabled, users[0].locked = False, True
    users[1].groups = [GRP]
    users[2].dn = f"CN=User 3,OU=Other,DC=example,DC=test"
    r = go(db, Dir(users))
    assert r.users_changed == 3
    by = {c["sam"]: c for c in r.changes}
    assert by["genex.u1"]["fields"]["enabled"] == [True, False] and by["genex.u1"]["fields"]["locked"] == [False, True]
    assert by["genex.u2"]["fields"]["groups_added"] == ["VPN Users"]
    assert "dn" in by["genex.u3"]["fields"]


def test_removed_then_restored(db, settings_row):
    users = [person(i) for i in range(1, 4)]
    go(db, Dir(users))
    r = go(db, Dir(users[:2]))
    assert r.users_removed == 1
    gone = db.query(DirectoryUser).filter_by(sam="genex.u3").one()
    assert gone.deleted_at is not None  # kept, not deleted: history stays
    r = go(db, Dir(users))
    assert [c["type"] for c in r.changes] == ["restored"]
    db.refresh(gone)
    assert gone.deleted_at is None


def test_mass_removal_is_refused_unless_forced(db, settings_row):
    users = [person(i) for i in range(1, 21)]
    go(db, Dir(users))
    r = go(db, Dir(users[:5]))  # 15 of 20 "gone": looks like a wrong base DN
    assert r.status == "failed" and "Refusing" in r.error
    assert r.users_removed == 0 and db.query(DirectoryUser).filter(DirectoryUser.deleted_at.is_not(None)).count() == 0
    r = go(db, Dir([]), force=False)  # an empty answer is refused too
    assert r.status == "failed"
    r = go(db, Dir(users[:5]), force=True)
    assert r.status == "success" and r.users_removed == 15


def test_directory_failure_leaves_snapshot_untouched(db, settings_row):
    users = [person(i) for i in range(1, 4)]
    go(db, Dir(users))
    d = Dir(users)
    d.fail = "connection refused"
    r = go(db, d)
    assert r.status == "failed" and "connection refused" in r.error and r.finished_at
    assert db.query(DirectoryUser).filter(DirectoryUser.deleted_at.is_not(None)).count() == 0


def test_only_one_run_at_a_time_and_stale_runs_are_replaced(db, settings_row):
    first = sync.start_run(db, DOM, "manual", "a")
    with pytest.raises(WorkflowError) as e:
        sync.start_run(db, DOM, "manual", "b")
    assert e.value.status == 409
    first.started_at = utcnow() - timedelta(hours=3)
    db.commit()
    second = sync.start_run(db, DOM, "scheduled")
    db.refresh(first)
    assert first.status == "failed" and "Timed out" in first.error and second.status == "queued"


def test_schedule_due_logic(db, settings_row):
    s = db.get(AdSettings, DOM)
    s.sync_enabled, s.sync_interval_minutes = True, 30
    db.commit()
    assert sync.due(db, s)  # never ran
    r = go(db, Dir([person(1)]))
    assert not sync.due(db, s)
    assert sync.due(db, s, now=r.started_at + timedelta(minutes=31))
    s.sync_enabled = False
    assert sync.next_due(db, s) is None


# ---------------------------------------------------------------- API
@pytest.fixture()
def client(db, settings_row):
    calls = []

    async def enqueue(name, *a):
        calls.append((name, a))

    app.state.arq = SimpleNamespace(enqueue_job=enqueue)
    app.dependency_overrides[get_db] = lambda: db
    c = TestClient(app)
    c.cookies.set("csrf_token", "t")
    c.headers["x-csrf-token"] = "t"
    c.calls = calls
    yield c
    app.dependency_overrides.clear()


def as_user(u):
    app.dependency_overrides[get_current_user] = lambda: u


def test_view_and_manage_are_separate_permissions(client, db, monkeypatch):
    monkeypatch.setattr("app.api.sync.audit", lambda *a, **k: None)
    viewer = make_user(db, "viewer", ["sync.view"])
    as_user(viewer)
    assert client.get("/api/v1/sync/summary").status_code == 200
    assert client.post("/api/v1/sync/run", json={}).status_code == 403
    assert client.put("/api/v1/sync/schedule", json={"enabled": True, "interval_minutes": 60}).status_code == 403
    nobody = make_user(db, "nobody", [])
    as_user(nobody)
    assert client.get("/api/v1/sync/runs").status_code == 403
    mgr = make_user(db, "mgr", ["sync.view", "sync.manage"])
    as_user(mgr)
    res = client.post("/api/v1/sync/run", json={})
    assert res.status_code == 202 and client.calls == [("sync_domain", (res.json()["id"],))]
    assert client.post("/api/v1/sync/run", json={}).status_code == 409  # already queued
    assert client.put("/api/v1/sync/schedule", json={"enabled": True, "interval_minutes": 1}).status_code == 422
    ok = client.put("/api/v1/sync/schedule", json={"enabled": True, "interval_minutes": 15})
    assert ok.status_code == 200 and ok.json()["enabled"] is True


def test_scoped_role_sees_only_its_ou_and_no_change_details(client, db):
    go(db, Dir([person(1), person(2, dn="CN=User 2,OU=Other,DC=example,DC=test")]))
    run_id = db.query(SyncRun).one().id
    scoped = make_user(db, "scoped", ["sync.view"], ou_scopes=[OU])
    as_user(scoped)
    items = client.get("/api/v1/sync/users").json()
    assert [u["sam"] for u in items["items"]] == ["genex.u1"]
    assert client.get("/api/v1/sync/summary").json()["users"] == 1
    d = client.get(f"/api/v1/sync/runs/{run_id}").json()
    assert d["changes"] == [] and d["changes_hidden"] is True
    full = make_user(db, "full", ["sync.view"])
    as_user(full)
    assert len(client.get(f"/api/v1/sync/runs/{run_id}").json()["changes"]) >= 2


def test_other_domains_history_is_not_reachable(client, db):
    other = AdSettings(name="Other", mode="mock", base_dn="DC=o,DC=test")
    db.add(other)
    db.commit()
    run = sync.start_run(db, other.id, "manual", "x")
    only_a = make_user(db, "only_a", ["sync.view"], domains=[db.get(AdSettings, DOM)])
    as_user(only_a)
    assert client.get(f"/api/v1/sync/runs/{run.id}").status_code == 404
    assert client.get(f"/api/v1/sync/runs?domain_id={other.id}").status_code == 404
