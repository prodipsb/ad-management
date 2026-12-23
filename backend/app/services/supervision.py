"""Supervisor <-> employee mapping with history. The open row (effective_to IS NULL) is the current one."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models import AppUser, SupervisorAssignment
from app.services.workflow import WorkflowError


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
