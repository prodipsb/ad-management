from types import SimpleNamespace

from app.api import supervisors as api
from app.models import DirectoryUser
from app.services import supervision
from tests.conftest import DOM, make_user

REQ = SimpleNamespace(client=None, headers={})


def test_bulk_assign_only_fills_gaps(db, settings_row, monkeypatch):
    monkeypatch.setattr(api, "audit", lambda *a, **k: None)
    admin = make_user(db, "boss", ["supervisor.manage", "domain.manage"])
    first = make_user(db, "sup1", ["password.reset.assigned", "domain.manage"])
    second = make_user(db, "sup2", ["password.reset.assigned", "domain.manage"])
    for i, (sam, enabled) in enumerate([("genex.a", True), ("genex.b", True), ("genex.off", False), ("sup2", True)]):
        db.add(DirectoryUser(domain_id=DOM, guid=str(i), sam=sam, display_name=sam, dn=f"CN={sam},DC=x",
                             enabled=enabled, department="IT"))
    db.commit()
    supervision.assign(db, admin, domain_id=DOM, employee_sam="genex.a", supervisor_id=first.id)
    db.commit()

    listed = api.unassigned("", None, DOM, db, admin)
    assert [r["sam"] for r in listed["rows"]] == ["genex.b", "sup2"] and listed["departments"] == ["IT"]

    body = api.BulkAssignIn(employee_sams=["GENEX.B", "genex.a", "genex.off", "sup2"], supervisor_id=second.id)
    out = api.assign_bulk(body, REQ, DOM, db, admin)
    assert out["assigned"] == 1
    assert {x["sam"] for x in out["skipped"]} == {"genex.a", "genex.off", "sup2"}  # sup2 cannot supervise itself
    assert supervision.current_for_employee(db, DOM, "genex.a").supervisor_id == first.id
    assert supervision.current_for_employee(db, DOM, "genex.b").supervisor_id == second.id
