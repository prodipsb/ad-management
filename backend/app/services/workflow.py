"""Provisioning workflow: request -> SOC versions -> confirmation -> approval -> IT provisioning.

Rules enforced here (not in the UI):
  * every suggestion edit is a new immutable SuggestionVersion;
  * confirmation and approval name an exact version and are void if the version is no longer current;
  * any edit after approval clears the approval and sends the request back to SOC;
  * separation of duties (settings.sod_enforce) between confirmer, approver and provisioner;
  * provisioning is claimed atomically so a double click or retry cannot create twice.
"""

import re
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import settings
from app.models import ProvisionRequest, RequestDecision, SuggestionVersion

PENDING_SOC = "pending_soc"
PENDING_CONFIRMATION = "pending_confirmation"
PENDING_APPROVAL = "pending_approval"
APPROVED = "approved"
REJECTED = "rejected"
PROVISIONING = "provisioning"
PROVISIONED = "provisioned"
FAILED = "failed"

EDITABLE = {PENDING_SOC, PENDING_CONFIRMATION, PENDING_APPROVAL, APPROVED, REJECTED}
OPEN_STATES = {PENDING_SOC, PENDING_CONFIRMATION, PENDING_APPROVAL, APPROVED, PROVISIONING, FAILED}

SAM_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,19}$")
SAM_MAX = 20  # AD limit, enforced centrally here
_FORBIDDEN_DN = re.compile(r"[\r\n\x00]")


class WorkflowError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.message = message
        self.status = status


def _actor(actor) -> tuple[int | None, str]:
    return (getattr(actor, "id", None), getattr(actor, "username", "") or "")


def validate_suggestion(display_name: str, sam: str, upn: str, ou_dn: str) -> list[str]:
    errors = []
    if not display_name.strip():
        errors.append("Display name is required.")
    if len(display_name) > 256 or _FORBIDDEN_DN.search(display_name):
        errors.append("Display name is invalid.")
    if len(sam) > SAM_MAX:
        errors.append(f"sAMAccountName '{sam}' is longer than {SAM_MAX} characters (AD limit).")
    elif not SAM_RE.match(sam.lower()):
        errors.append("sAMAccountName may only contain a-z, 0-9, '.', '_' and '-'.")
    if not re.match(r"^[^@\s]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$", upn):
        errors.append("UPN is not a valid user@suffix.")
    elif upn.split("@", 1)[0].lower() != sam.lower():
        errors.append("UPN prefix must equal the sAMAccountName.")
    if not re.match(r"^(OU|CN|DC)=", ou_dn, re.I) or _FORBIDDEN_DN.search(ou_dn):
        errors.append("Target OU is not a valid distinguished name.")
    return errors


def current_version(req: ProvisionRequest) -> SuggestionVersion | None:
    return req.versions[-1] if req.versions else None


def version_of(req: ProvisionRequest, no: int) -> SuggestionVersion | None:
    return next((v for v in req.versions if v.version_no == no), None)


def db_conflicts(db: Session, req: ProvisionRequest, v: SuggestionVersion) -> list[str]:
    """Collisions with other open requests and already provisioned accounts (case-insensitive)."""
    problems = []
    others = db.execute(
        select(ProvisionRequest, SuggestionVersion)
        .join(SuggestionVersion, (SuggestionVersion.request_id == ProvisionRequest.id)
              & (SuggestionVersion.version_no == ProvisionRequest.current_version))
        .where(ProvisionRequest.id != req.id, ProvisionRequest.domain_id == req.domain_id,
               ProvisionRequest.status.in_(OPEN_STATES | {PROVISIONED}))
    ).all()
    for other, ov in others:
        if ov.sam.lower() == v.sam.lower():
            problems.append(f"sAMAccountName '{v.sam}' is already used by request #{other.id}.")
        if ov.upn.lower() == v.upn.lower():
            problems.append(f"UPN '{v.upn}' is already used by request #{other.id}.")
    return problems


def _supersede(db: Session, req: ProvisionRequest, actions: tuple[str, ...]) -> None:
    db.execute(
        update(RequestDecision)
        .where(RequestDecision.request_id == req.id, RequestDecision.action.in_(actions),
               RequestDecision.superseded_at.is_(None))
        .values(superseded_at=utcnow())
    )


def _record(db: Session, req: ProvisionRequest, action: str, version_no: int, actor, reason: str = "") -> RequestDecision:
    uid, name = _actor(actor)
    d = RequestDecision(request_id=req.id, version_no=version_no, action=action, actor_id=uid,
                        actor_name=name, reason=reason or "")
    db.add(d)
    return d


def active_decision(db: Session, req: ProvisionRequest, action: str, version_no: int) -> RequestDecision | None:
    return db.scalar(
        select(RequestDecision).where(
            RequestDecision.request_id == req.id, RequestDecision.action == action,
            RequestDecision.version_no == version_no, RequestDecision.superseded_at.is_(None),
        ).order_by(RequestDecision.id.desc()).limit(1)
    )


def _lock(db: Session, request_id: int) -> ProvisionRequest:
    req = db.scalar(select(ProvisionRequest).where(ProvisionRequest.id == request_id).with_for_update())
    if not req:
        raise WorkflowError("Request not found.", 404)
    return req


# ---------------------------------------------------------------------------
def create_request(db: Session, actor, *, domain_id: int, first_name: str, last_name: str, display_name: str, sam: str, upn: str,
                   ou_dn: str, team: str = "", department: str = "", employee_type: str = "",
                   supervisor_username: str = "", groups: list[str] | None = None, batch_ref: str = "",
                   comment: str = "") -> ProvisionRequest:
    errors = validate_suggestion(display_name, sam, upn, ou_dn)
    if not first_name.strip() or not last_name.strip():
        errors.append("First and last name are required.")
    if errors:
        raise WorkflowError(" ".join(errors), 422)
    uid, name = _actor(actor)
    req = ProvisionRequest(domain_id=domain_id, first_name=first_name.strip(), last_name=last_name.strip(), team=team,
                           department=department, employee_type=employee_type,
                           supervisor_username=supervisor_username, groups=groups or [], batch_ref=batch_ref,
                           created_by=uid, created_by_name=name, status=PENDING_SOC, current_version=1)
    db.add(req)
    db.flush()
    v = SuggestionVersion(request=req, version_no=1, display_name=display_name.strip(), sam=sam, upn=upn,
                          ou_dn=ou_dn, comment=comment, created_by=uid, created_by_name=name)
    db.add(v)
    db.flush()
    conflicts = db_conflicts(db, req, v)
    if conflicts:
        raise WorkflowError(" ".join(conflicts), 409)
    return req


def edit_suggestion(db: Session, actor, request_id: int, *, display_name: str, sam: str, upn: str, ou_dn: str,
                    comment: str = "") -> ProvisionRequest:
    req = _lock(db, request_id)
    if req.status not in EDITABLE:
        raise WorkflowError(f"A request in state '{req.status}' can no longer be edited.")
    errors = validate_suggestion(display_name, sam, upn, ou_dn)
    if errors:
        raise WorkflowError(" ".join(errors), 422)
    prev = current_version(req)
    if (prev.display_name, prev.sam, prev.upn, prev.ou_dn) == (display_name.strip(), sam, upn, ou_dn) \
            and (prev.comment or "") == (comment or ""):
        raise WorkflowError("Nothing changed; no new version created.", 422)
    uid, name = _actor(actor)
    no = req.current_version + 1
    v = SuggestionVersion(request=req, version_no=no, display_name=display_name.strip(), sam=sam, upn=upn,
                          ou_dn=ou_dn, comment=comment, created_by=uid, created_by_name=name)
    db.add(v)
    db.flush()
    conflicts = db_conflicts(db, req, v)
    if conflicts:
        db.rollback()
        raise WorkflowError(" ".join(conflicts), 409)
    # Anything confirmed or approved for an older version is void.
    _supersede(db, req, ("confirm", "approve", "submit"))
    req.current_version = no
    req.approved_version = None
    req.status = PENDING_SOC
    _record(db, req, "edit", no, actor, comment)
    db.flush()
    return req


def submit_to_production(db: Session, actor, request_id: int, conflicts: list[str] | None = None) -> ProvisionRequest:
    """SOC sends the final version to the Production Team."""
    req = _lock(db, request_id)
    if req.status != PENDING_SOC:
        raise WorkflowError(f"Only requests in '{PENDING_SOC}' can be submitted (now '{req.status}').")
    if conflicts:
        raise WorkflowError("Availability check failed: " + " ".join(conflicts), 409)
    req.status = PENDING_CONFIRMATION
    _record(db, req, "submit", req.current_version, actor)
    db.flush()
    return req


def confirm(db: Session, actor, request_id: int, version_no: int) -> ProvisionRequest:
    req = _lock(db, request_id)
    if req.status != PENDING_CONFIRMATION:
        raise WorkflowError(f"Request is '{req.status}', not awaiting confirmation.")
    _require_current(req, version_no)
    req.status = PENDING_APPROVAL
    _record(db, req, "confirm", version_no, actor)
    db.flush()
    return req


def return_to_soc(db: Session, actor, request_id: int, reason: str) -> ProvisionRequest:
    req = _lock(db, request_id)
    if req.status not in (PENDING_CONFIRMATION, PENDING_APPROVAL):
        raise WorkflowError(f"Request is '{req.status}' and cannot be returned.")
    if len((reason or "").strip()) < 3:
        raise WorkflowError("A reason is required.", 422)
    _supersede(db, req, ("confirm", "submit"))
    req.status = PENDING_SOC
    _record(db, req, "return", req.current_version, actor, reason.strip())
    db.flush()
    return req


def _require_current(req: ProvisionRequest, version_no: int) -> None:
    if version_no != req.current_version:
        raise WorkflowError(
            f"Version {version_no} is no longer current (current is {req.current_version}). Review the latest version.")


def approve(db: Session, actor, request_id: int, version_no: int) -> ProvisionRequest:
    req = _lock(db, request_id)
    if req.status != PENDING_APPROVAL:
        raise WorkflowError(f"Request is '{req.status}', not awaiting approval.")
    _require_current(req, version_no)
    uid, _ = _actor(actor)
    if settings.sod_enforce:
        confirmer = active_decision(db, req, "confirm", version_no)
        if confirmer and confirmer.actor_id == uid:
            raise WorkflowError("Separation of duties: you confirmed this version, so someone else must approve it.", 403)
        if req.created_by == uid:
            raise WorkflowError("Separation of duties: the requester cannot approve their own request.", 403)
    req.status = APPROVED
    req.approved_version = version_no
    _record(db, req, "approve", version_no, actor)
    db.flush()
    return req


def reject(db: Session, actor, request_id: int, version_no: int, reason: str) -> ProvisionRequest:
    req = _lock(db, request_id)
    if req.status != PENDING_APPROVAL:
        raise WorkflowError(f"Request is '{req.status}', not awaiting approval.")
    _require_current(req, version_no)
    if len((reason or "").strip()) < 3:
        raise WorkflowError("A reason is mandatory when rejecting.", 422)
    req.status = REJECTED
    req.approved_version = None
    _record(db, req, "reject", version_no, actor, reason.strip())
    db.flush()
    return req


# ---------------------------------------------------------------------------
# Provisioning claim / result
# ---------------------------------------------------------------------------
def claim_for_provisioning(db: Session, actor, request_id: int) -> tuple[ProvisionRequest, SuggestionVersion]:
    """Atomically move approved/failed -> provisioning. Raises unless the approval is valid for the current version."""
    req = _lock(db, request_id)
    if req.status == PROVISIONED:
        raise WorkflowError("Already provisioned.", 409)
    if req.status not in (APPROVED, FAILED):
        raise WorkflowError(f"Request is '{req.status}'; only approved requests can be provisioned.")
    ver_no = req.approved_version
    if ver_no is None or ver_no != req.current_version:
        raise WorkflowError("The approval does not cover the current version. A new approval is required.")
    approval = active_decision(db, req, "approve", ver_no)
    if not approval:
        raise WorkflowError("No valid approval record for the current version.")
    uid, _ = _actor(actor)
    if settings.sod_enforce and approval.actor_id == uid:
        raise WorkflowError("Separation of duties: the approver cannot also provision this request.", 403)
    prev = req.status
    res = db.execute(
        update(ProvisionRequest)
        .where(ProvisionRequest.id == req.id, ProvisionRequest.status == prev)
        .values(status=PROVISIONING, attempts=ProvisionRequest.attempts + 1)
    )
    if res.rowcount != 1:
        raise WorkflowError("Another provisioning attempt is already running.", 409)
    db.refresh(req)
    _record(db, req, "provision", ver_no, actor, "started")
    db.flush()
    return req, version_of(req, ver_no)


def mark_provisioned(db: Session, req: ProvisionRequest, actor, *, guid: str, sid: str, dn: str,
                     version_no: int) -> None:
    _, name = _actor(actor)
    req.status = PROVISIONED
    req.ad_guid, req.ad_sid, req.ad_dn = guid, sid, dn
    req.provisioned_version = version_no
    req.provisioned_by = name
    req.provisioned_at = utcnow()
    req.last_error = None
    db.flush()


def mark_failed(db: Session, req: ProvisionRequest, error: str, *, guid: str | None = None, sid: str | None = None,
                dn: str | None = None) -> None:
    req.status = FAILED
    req.last_error = error[:2000]
    if guid:  # an object exists (verification failed): keep its identity so a retry reconciles instead of recreating
        req.ad_guid, req.ad_sid, req.ad_dn = guid, sid, dn
    db.flush()
