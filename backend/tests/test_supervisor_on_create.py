"""A supervisor chosen at creation time is validated and assigned once the account exists."""

import pytest

from app.services import supervision, workflow
from app.services.workflow import WorkflowError
from tests.conftest import DOM, make_user
from tests.test_workflow import new_req, people, run, to_approved  # noqa: F401  (people is a fixture)

SUP = ["password.reset.assigned", "supervisor.view"]


def _set_supervisor(db, r, name):
    r.supervisor_username = name
    db.commit()


def test_eligible_needs_permission_activity_and_domain_access(db, settings_row):
    ok = make_user(db, "sup.ok", SUP)
    make_user(db, "sup.nodomain", SUP, domains=[])
    make_user(db, "sup.off", SUP).is_active = False
    make_user(db, "plain", ["ad.user.view"])
    db.commit()
    assert [u.id for u in supervision.eligible(db, DOM)] == [ok.id]
    assert supervision.find_eligible(db, DOM, "  SUP.OK ").id == ok.id
    assert supervision.find_eligible(db, DOM, "") is None
    with pytest.raises(WorkflowError, match="not a supervisor"):
        supervision.find_eligible(db, DOM, "sup.nodomain")


def test_provisioning_assigns_the_chosen_supervisor(db, ad, settings_row, people):
    sup = make_user(db, "sup1", SUP)
    r = new_req(db, people["prod"])
    _set_supervisor(db, r, "sup1")
    to_approved(db, people, r)
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.PROVISIONED and not out.last_error
    cur = supervision.current_for_employee(db, DOM, out.current_version and workflow.current_version(out).sam)
    assert cur.supervisor_id == sup.id and cur.employee_guid == out.ad_guid


def test_unusable_supervisor_does_not_fail_a_created_account(db, ad, settings_row, people):
    sup = make_user(db, "sup1", SUP)
    r = new_req(db, people["prod"])
    _set_supervisor(db, r, "sup1")
    to_approved(db, people, r)
    sup.is_active = False
    db.commit()
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.PROVISIONED
    assert "supervisor was not assigned" in out.last_error
    assert supervision.employees_of(db, sup.id, DOM) == []
