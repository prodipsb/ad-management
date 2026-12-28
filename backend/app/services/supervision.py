"""Supervisor <-> employee mapping with history. The open row (effective_to IS NULL) is the current one."""

import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.deps import user_permissions
from app.core.domains import can_use_domain
from app.models import AppUser, SupervisorAssignment
from app.services.workflow import WorkflowError


log = logging.getLogger(__name__)


def eligible(db: Session, domain_id: int) -> list[AppUser]:
    """Who may be a supervisor here: active, allowed to reset assigned staff, and with access to this domain."""
    users = db.scalars(select(AppUser).where(AppUser.is_active.is_(True)).order_by(AppUser.username)).all()
    return [u for u in users
            if "password.reset.assigned" in user_permissions(u) and can_use_domain(db, u, domain_id)]


def find_eligible(db: Session, domain_id: int, username: str) -> AppUser | None:
    """The supervisor named, or None when no name was given. An unknown or unsuitable name is an error."""
    name = (username or "").strip().lower()
    if not name:
        return None
    for u in eligible(db, domain_id):
        if u.username.lower() == name:
            return u
    raise WorkflowError(f"'{username.strip()}' is not a supervisor for this domain. The app user must be active, "
                        "have the Supervisor role and have access to the domain.", 422)


def link_new_account(db: Session, actor, *, domain_id: int, username: str, employee_sam: str, employee_name: str,
                     employee_guid: str | None) -> str | None:
    """Assign the chosen supervisor to an account that was just created. The account already exists, so this
    never raises: it returns a warning for the operator instead."""
    if not (username or "").strip():
        return None
    try:
        sup = find_eligible(db, domain_id, username)
        cur = current_for_employee(db, domain_id, employee_sam)
        if not (cur and cur.supervisor_id == sup.id):
            assign(db, actor, domain_id=domain_id, employee_sam=employee_sam, supervisor_id=sup.id,
                   employee_name=employee_name, employee_guid=employee_guid, note="Set when the account was created")
            db.commit()
        return None
    except Exception as e:
        db.rollback()
        reason = e.message if isinstance(e, WorkflowError) else "unexpected error"
        log.warning("Supervisor not assigned to %s: %s", employee_sam, reason)
        return f"Account created, but the supervisor was not assigned: {reason} Assign it on the Supervisors page."


def current_for_employee(db: Session, domain_id: int, sam: str) -> SupervisorAssignment | None:
    return db.scalar(select(SupervisorAssignment).where(
        SupervisorAssignment.domain_id == domain_id,
        func_lower(SupervisorAssignment.employee_sam) == sam.lower(), SupervisorAssignment.effective_to.is_(None)))


def func_lower(col):
    from sqlalchemy import func

    return func.lower(col)


def assign(db: Session, actor, *, domain_id: int, employee_sam: str, supervisor_id: int, employee_name: str = "",
           employee_guid: str | None = None, note: str = "") -> SupervisorAssignment:
    sup = db.get(AppUser, supervisor_id)
    if not sup or not sup.is_active:
        raise WorkflowError("Supervisor not found or inactive.", 404)
    sam = employee_sam.strip()
    if not sam or len(sam) > 20:
        raise WorkflowError("Employee sAMAccountName is invalid.", 422)
    if sam.lower() == sup.username.lower():
        raise WorkflowError("A supervisor cannot be assigned to themselves.", 422)
    cur = current_for_employee(db, domain_id, sam)
    if cur and cur.supervisor_id == supervisor_id:
        raise WorkflowError("Employee already has this supervisor.", 409)
    now = utcnow()
    if cur:
        cur.effective_to = now
    row = SupervisorAssignment(domain_id=domain_id, employee_sam=sam, employee_name=employee_name, employee_guid=employee_guid,
                               supervisor_id=supervisor_id, effective_from=now,
                               changed_by=getattr(actor, "username", ""), note=note[:255])
    db.add(row)
    db.flush()
    return row


def unassign(db: Session, actor, domain_id: int, employee_sam: str) -> None:
    cur = current_for_employee(db, domain_id, employee_sam)
    if not cur:
        raise WorkflowError("Employee has no supervisor.", 404)
    cur.effective_to = utcnow()
    cur.changed_by = getattr(actor, "username", "")
    db.flush()


def employees_of(db: Session, supervisor_id: int, domain_id: int) -> list[SupervisorAssignment]:
    return list(db.scalars(select(SupervisorAssignment).where(
        SupervisorAssignment.supervisor_id == supervisor_id, SupervisorAssignment.domain_id == domain_id,
        SupervisorAssignment.effective_to.is_(None))
        .order_by(SupervisorAssignment.employee_sam)))


def is_assigned(db: Session, domain_id: int, supervisor_id: int, sam: str) -> bool:
    cur = current_for_employee(db, domain_id, sam)
    return bool(cur and cur.supervisor_id == supervisor_id)
