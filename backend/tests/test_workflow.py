import pytest

from app.core.config import settings
from app.models import ProvisionRequest, SuggestionVersion
from app.services import provision_flow, workflow
from app.services.workflow import WorkflowError
from tests.conftest import DOM, FakeAd, make_user

OU = FakeAd.OU


def new_req(db, creator, sam="genex.alice12345", display="Alice Roy", **kw):
    r = workflow.create_request(db, creator, domain_id=DOM, first_name="Alice", last_name="Roy", display_name=display, sam=sam,
                                upn=f"{sam}@example.test", ou_dn=OU, **kw)
    db.commit()
    return r


@pytest.fixture()
def people(db):
    return {n: make_user(db, n) for n in ("prod", "soc", "conf", "appr", "appr2", "it", "it2")}


def to_approved(db, people, r):
    workflow.submit_to_production(db, people["soc"], r.id)
    workflow.confirm(db, people["conf"], r.id, r.current_version)
    workflow.approve(db, people["appr"], r.id, r.current_version)
    db.commit()


# ---------------- naming rules / versions ----------------
def test_sam_over_20_chars_rejected(db, people):
    with pytest.raises(WorkflowError, match="20"):
        new_req(db, people["prod"], sam="genex.averyveryverylongname")


def test_upn_must_match_sam(db, people):
    with pytest.raises(WorkflowError, match="UPN prefix"):
        workflow.create_request(db, people["prod"], domain_id=DOM, first_name="A", last_name="B", display_name="A B",
                                sam="genex.ab", upn="other@example.test", ou_dn=OU)


def test_edit_creates_new_version_and_keeps_old(db, people):
    r = new_req(db, people["prod"])
    workflow.edit_suggestion(db, people["soc"], r.id, display_name="Alice Roy 2", sam="genex.alice12346",
                             upn="genex.alice12346@example.test", ou_dn=OU, comment="taken")
    db.commit()
    assert [v.version_no for v in r.versions] == [1, 2]
    assert r.versions[0].sam == "genex.alice12345"
    assert r.current_version == 2


def test_noop_edit_creates_no_version(db, people):
    r = new_req(db, people["prod"])
    with pytest.raises(WorkflowError, match="Nothing changed"):
        workflow.edit_suggestion(db, people["soc"], r.id, display_name="Alice Roy", sam="genex.alice12345",
                                 upn="genex.alice12345@example.test", ou_dn=OU)


def test_versions_are_immutable(db, people):
    r = new_req(db, people["prod"])
    v = r.versions[0]
    v.sam = "genex.hacked"
    with pytest.raises(ValueError, match="immutable"):
        db.flush()
    db.rollback()
    v = db.query(SuggestionVersion).first()
    db.delete(v)
    with pytest.raises(ValueError, match="immutable"):
        db.flush()


def test_case_insensitive_collision_with_open_request(db, people):
    new_req(db, people["prod"], sam="genex.bob123456", display="Bob One")
    with pytest.raises(WorkflowError, match="already used"):
        new_req(db, people["prod"], sam="GENEX.BOB123456", display="Bob Two")


# ---------------- approvals bound to a version ----------------
def test_confirm_and_approve_must_name_current_version(db, people):
    r = new_req(db, people["prod"])
    workflow.submit_to_production(db, people["soc"], r.id)
    with pytest.raises(WorkflowError, match="no longer current"):
        workflow.confirm(db, people["conf"], r.id, 7)
    workflow.confirm(db, people["conf"], r.id, 1)
    with pytest.raises(WorkflowError, match="no longer current"):
        workflow.approve(db, people["appr"], r.id, 2)


def test_cannot_approve_before_confirmation(db, people):
    r = new_req(db, people["prod"])
    workflow.submit_to_production(db, people["soc"], r.id)
    with pytest.raises(WorkflowError, match="not awaiting approval"):
        workflow.approve(db, people["appr"], r.id, 1)


def test_reject_needs_reason_and_is_recorded(db, people):
    r = new_req(db, people["prod"])
    workflow.submit_to_production(db, people["soc"], r.id)
    workflow.confirm(db, people["conf"], r.id, 1)
    with pytest.raises(WorkflowError, match="mandatory"):
        workflow.reject(db, people["appr"], r.id, 1, "  ")
    workflow.reject(db, people["appr"], r.id, 1, "wrong team")
    assert r.status == workflow.REJECTED


def test_edit_after_approval_invalidates_it(db, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    assert r.status == workflow.APPROVED and r.approved_version == 1
    workflow.edit_suggestion(db, people["soc"], r.id, display_name="Alice Roy", sam="genex.alice99999",
                             upn="genex.alice99999@example.test", ou_dn=OU)
    assert r.status == workflow.PENDING_SOC and r.approved_version is None
    with pytest.raises(WorkflowError, match="only approved"):
        workflow.claim_for_provisioning(db, people["it"], r.id)
    # a full new approval round is needed and it names version 2
    workflow.submit_to_production(db, people["soc"], r.id)
    workflow.confirm(db, people["conf"], r.id, 2)
    workflow.approve(db, people["appr"], r.id, 2)
    assert r.approved_version == 2


def test_stale_approval_record_cannot_provision(db, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    r.current_version = 2  # simulate tampering: approval row is for v1 only
    with pytest.raises(WorkflowError, match="does not cover"):
        workflow.claim_for_provisioning(db, people["it"], r.id)


# ---------------- separation of duties ----------------
def test_confirmer_cannot_approve(db, people):
    r = new_req(db, people["prod"])
    workflow.submit_to_production(db, people["soc"], r.id)
    workflow.confirm(db, people["conf"], r.id, 1)
    with pytest.raises(WorkflowError, match="Separation"):
        workflow.approve(db, people["conf"], r.id, 1)


def test_requester_cannot_approve_own_request(db, people):
    r = new_req(db, people["prod"])
    workflow.submit_to_production(db, people["soc"], r.id)
    workflow.confirm(db, people["conf"], r.id, 1)
    with pytest.raises(WorkflowError, match="requester"):
        workflow.approve(db, people["prod"], r.id, 1)


def test_approver_cannot_provision(db, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    with pytest.raises(WorkflowError, match="approver cannot also provision"):
        workflow.claim_for_provisioning(db, people["appr"], r.id)


def test_sod_can_be_switched_off(db, people, monkeypatch):
    monkeypatch.setattr(settings, "sod_enforce", False)
    r = new_req(db, people["prod"])
    workflow.submit_to_production(db, people["soc"], r.id)
    workflow.confirm(db, people["conf"], r.id, 1)
    workflow.approve(db, people["conf"], r.id, 1)
    assert r.status == workflow.APPROVED


# ---------------- provisioning ----------------
def run(db, ad, s, people, r, who="it"):
    return provision_flow.provision(db, ad, s, people[who], r.id)


def test_happy_path_records_identity_and_hands_over_password(db, ad, settings_row, people, no_side_effects):
    r = new_req(db, people["prod"], groups=["VPN Users"])
    to_approved(db, people, r)
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.PROVISIONED
    assert out.ad_guid and out.ad_sid.startswith("S-1-5-21") and out.ad_dn == f"CN=Alice Roy,{OU}"
    assert ad.users["genex.alice12345"]["cls"] == "inetOrgPerson"
    assert ad.users["genex.alice12345"]["must_change"] is True
    assert ad.users["genex.alice12345"]["groups"] == [ad.groups["VPN Users"]]
    pw = no_side_effects.secrets[f"prov:{r.id}"]
    assert pw == ad.passwords["genex.alice12345"] and len(pw) >= 14
    assert pw not in (out.last_error or "")


def test_provisioning_is_idempotent(db, ad, settings_row, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    run(db, ad, settings_row, people, r)
    with pytest.raises(WorkflowError, match="Already provisioned"):
        run(db, ad, settings_row, people, r)
    assert ad.create_calls == 1


def test_concurrent_claim_loses(db, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    workflow.claim_for_provisioning(db, people["it"], r.id)
    with pytest.raises(WorkflowError, match="only approved"):
        workflow.claim_for_provisioning(db, people["it2"], r.id)


def test_ad_recheck_catches_name_taken_after_approval(db, ad, settings_row, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    ad.users["genex.alice12345"] = {"sam": "genex.alice12345", "display": "Someone", "dn": f"CN=Someone,{OU}",
                                    "upn": "x@example.test", "guid": "g", "enabled": True, "cls": "user",
                                    "groups": [], "must_change": False}
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.FAILED and "now exists" in out.last_error
    assert ad.create_calls == 0


def test_create_failure_then_retry_succeeds(db, ad, settings_row, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    ad.fail_create = "password rejected"
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.FAILED and "password rejected" in out.last_error
    ad.fail_create = None
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.PROVISIONED and out.attempts == 2 and ad.create_calls == 2


def test_failed_verification_keeps_identity_and_retry_reconciles(db, ad, settings_row, people):
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    ad.break_class = True
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.FAILED and "objectClass contains inetOrgPerson" in out.last_error
    assert out.ad_guid  # object exists and is remembered
    # operator fixes the object; retry must NOT create a second account
    ad.users["genex.alice12345"]["cls"] = "inetOrgPerson"
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.PROVISIONED and ad.create_calls == 1


def test_unknown_group_fails_before_creation(db, ad, settings_row, people):
    r = new_req(db, people["prod"], groups=["Domain Admins"])
    to_approved(db, people, r)
    out = run(db, ad, settings_row, people, r)
    assert out.status == workflow.FAILED and "Group not found" in out.last_error and ad.create_calls == 0


def test_real_ad_writes_blocked_until_validated(db, ad, settings_row, people):
    settings_row.inetorg_validated = False
    r = new_req(db, people["prod"])
    to_approved(db, people, r)
    with pytest.raises(workflow.WorkflowError, match="validation checklist"):
        run(db, ad, settings_row, people, r)
    assert db.get(ProvisionRequest, r.id).status == workflow.APPROVED and ad.create_calls == 0
    settings_row.inetorg_validated = True
    assert run(db, ad, settings_row, people, r).status == workflow.PROVISIONED


def test_submit_blocked_when_availability_check_fails(db, people):
    r = new_req(db, people["prod"])
    with pytest.raises(WorkflowError, match="Availability"):
        workflow.submit_to_production(db, people["soc"], r.id, ["sAMAccountName exists in AD."])
