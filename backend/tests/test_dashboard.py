from datetime import timedelta

from app.core.clock import utcnow
from app.models import AuditLog, DirectoryUser, ProvisionRequest
from app.services import dashboard
from tests.conftest import DOM, make_user


def log(db, action, result="success", days_ago=1, domain_id=DOM):
    db.add(AuditLog(action=action, result=result, domain_id=domain_id, created_at=utcnow() - timedelta(days=days_ago)))


def test_activity_counts_this_and_previous_period_for_one_domain(db, settings_row):
    log(db, "ad.user.create")
    log(db, "request.provision")
    log(db, "password.reset")
    log(db, "ad.user.reset_password", "failure")
    log(db, "ad.user.reset_password.mail", "failure")  # not a failed AD action
    log(db, "ad.import.upload")  # not a change in AD
    log(db, "ad.user.create", days_ago=40)
    log(db, "ad.user.create", domain_id=DOM + 1)
    db.commit()
    a = dashboard.activity(db, DOM, 30, utcnow())
    assert a["totals"] == {"created": 2, "resets": 1, "failed": 1, "changes": 3}
    assert a["previous"]["created"] == 1
    assert sum(h["changes"] for h in a["hours"]) == 3


def test_sections_follow_permissions_and_ou_scope(db, settings_row):
    for i, (dn, enabled, locked) in enumerate([("CN=a,OU=In,DC=x", True, True), ("CN=b,OU=In,DC=x", False, False),
                                               ("CN=c,OU=Out,DC=x", True, False)]):
        db.add(DirectoryUser(domain_id=DOM, guid=str(i), sam=str(i), dn=dn, enabled=enabled, locked=locked))
    db.add(ProvisionRequest(domain_id=DOM, first_name="a", last_name="b", status="pending_approval"))
    db.commit()
    viewer = make_user(db, "v", ["ad.user.view"], ou_scopes=["OU=In,DC=x"])
    d = dashboard.build(db, settings_row, viewer, 30)
    assert (d["directory"]["total"], d["directory"]["locked"], d["directory"]["disabled"]) == (2, 1, 1)
    assert [x["key"] for x in d["attention"]] == ["locked"] and d["alerts"] is None

    approver = make_user(db, "a", ["request.view", "request.approve"])
    d = dashboard.build(db, settings_row, approver, 30)
    assert d["directory"] is None
    assert [(x["key"], x["count"]) for x in d["attention"]] == [("pending_approval", 1)]
