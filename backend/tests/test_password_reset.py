import pytest

from app.core.config import settings
from app.models import PasswordResetLog
from app.services import mailer, password_reset, supervision
from app.services.ad.base import NewUser
from app.services.workflow import WorkflowError
from tests.conftest import DOM, FakeAd, make_user

OU = FakeAd.OU


@pytest.fixture()
def env(db, ad, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subj, body: sent.append((to, subj, body)))
    for sam in ("genex.emp1", "genex.emp2"):
        ad.create_user(NewUser(ou_dn=OU, cn=sam, sam=sam, upn=f"{sam}@example.test", display_name=sam,
                               given_name="E", sn="M", password="Old-Passw0rd!"))
    sup = make_user(db, "sup1", ["password.reset.assigned", "supervisor.view"])
    other = make_user(db, "sup2", ["password.reset.assigned"])
    admin = make_user(db, "boss", ["supervisor.manage"])
    supervision.assign(db, admin, domain_id=DOM, employee_sam="genex.emp1", supervisor_id=sup.id)
    db.commit()
    return type("E", (), {"sent": sent, "sup": sup, "other": other, "admin": admin, "ad": ad})


def test_supervisor_resets_assigned_employee_password_goes_only_to_email(db, ad, env):
    log = password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")
    assert log.reset_result == "success" and log.delivery_result == "sent"
    to, _, body = env.sent[0]
    new_pw = ad.passwords[ad.find_by_sam("genex.emp1").guid]
    assert to == env.sup.email and new_pw in body and new_pw != "Old-Passw0rd!"
    row = db.query(PasswordResetLog).one()
    assert new_pw not in str({c.name: getattr(row, c.name) for c in row.__table__.columns})
    assert not hasattr(PasswordResetLog, "password")


def test_supervisor_cannot_reset_unassigned_or_foreign_employee(db, ad, env):
    with pytest.raises(WorkflowError) as e:
        password_reset.reset(db, ad, env.sup, DOM, "genex.emp2", "supervisor")
    assert e.value.status == 403
    with pytest.raises(WorkflowError):
        password_reset.reset(db, ad, env.other, DOM, "genex.emp1", "supervisor")
    with pytest.raises(WorkflowError):  # nonexistent: same refusal, no enumeration
        password_reset.reset(db, ad, env.sup, DOM, "genex.nobody", "supervisor")
    assert env.sent == []


def test_cannot_use_monitoring_scope_without_permission(db, ad, env):
    with pytest.raises(WorkflowError, match="Not allowed"):
        password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "monitoring")


def test_monitoring_requires_explicit_ou_scope(db, ad, env):
    unscoped = make_user(db, "mon0", ["password.reset.monitoring"])
    with pytest.raises(WorkflowError, match="explicit scope"):
        password_reset.reset(db, ad, unscoped, DOM, "genex.emp2", "monitoring")
    wrong = make_user(db, "mon1", ["password.reset.monitoring"], ou_scopes=["OU=Elsewhere,DC=example,DC=test"])
    with pytest.raises(WorkflowError, match="outside your scope"):
        password_reset.reset(db, ad, wrong, DOM, "genex.emp2", "monitoring")
    ok = make_user(db, "mon2", ["password.reset.monitoring"], ou_scopes=[OU])
    assert password_reset.reset(db, ad, ok, DOM, "genex.emp2", "monitoring").delivery_result == "sent"


def test_no_email_address_means_no_reset(db, ad, env):
    env.sup.email = None
    with pytest.raises(WorkflowError, match="no e-mail"):
        password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")


def test_mail_failure_is_recorded_without_password(db, ad, env, monkeypatch):
    def boom(*a):
        raise mailer.MailError("SMTP delivery failed (SMTPException).")

    monkeypatch.setattr(mailer, "send", boom)
    log = password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")
    assert log.reset_result == "success" and log.delivery_result == "failed"
    assert ad.passwords[ad.find_by_sam("genex.emp1").guid] not in (log.error or "")


def test_ad_failure_is_recorded(db, ad, env):
    ad.fail_create = "reset"
    with pytest.raises(WorkflowError, match="reset failed"):
        password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")
    assert db.query(PasswordResetLog).one().reset_result == "failed" and env.sent == []


def test_rate_limit(db, ad, env, monkeypatch):
    monkeypatch.setattr(settings, "reset_rate_per_target_hour", 2)
    password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")
    password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")
    with pytest.raises(WorkflowError) as e:
        password_reset.reset(db, ad, env.sup, DOM, "genex.emp1", "supervisor")
    assert e.value.status == 429


# ---------------- supervisor mapping ----------------
def test_reassignment_keeps_history(db, env):
    new_sup = make_user(db, "sup3")
    supervision.assign(db, env.admin, domain_id=DOM, employee_sam="genex.emp1", supervisor_id=new_sup.id, note="moved")
    db.commit()
    assert supervision.current_for_employee(db, DOM, "GENEX.EMP1").supervisor_id == new_sup.id
    assert supervision.employees_of(db, env.sup.id, DOM) == []
    from app.models import SupervisorAssignment

    rows = db.query(SupervisorAssignment).filter_by(employee_sam="genex.emp1").order_by(SupervisorAssignment.id).all()
    assert len(rows) == 2 and rows[0].effective_to is not None and rows[1].effective_to is None
    assert rows[1].changed_by == "boss"


def test_assign_same_supervisor_twice_and_self_assignment_rejected(db, env):
    with pytest.raises(WorkflowError, match="already has"):
        supervision.assign(db, env.admin, domain_id=DOM, employee_sam="genex.emp1", supervisor_id=env.sup.id)
    with pytest.raises(WorkflowError, match="themselves"):
        supervision.assign(db, env.admin, domain_id=DOM, employee_sam="sup1", supervisor_id=env.sup.id)
