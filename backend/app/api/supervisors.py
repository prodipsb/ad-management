"""Supervisor mapping and scoped password reset."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import client_ip, require, require_any, user_permissions
from app.core.domains import domain_for
from app.db import get_db
from app.models import AppUser, DirectoryUser, PasswordResetLog, SupervisorAssignment
from app.services import password_reset, reports, supervision, workflow
from app.services.ad import directory_for
from app.services.ad.base import DirectoryError
from app.services.audit import audit

router = APIRouter(prefix="/supervisors", tags=["supervisors"])
reset_router = APIRouter(prefix="/password-reset", tags=["password reset"])


def _row(a: SupervisorAssignment, sup_name: str = "") -> dict:
    return {"id": a.id, "domain_id": a.domain_id, "employee_sam": a.employee_sam, "employee_name": a.employee_name,
            "supervisor_id": a.supervisor_id, "supervisor": sup_name, "effective_from": a.effective_from,
            "effective_to": a.effective_to, "changed_by": a.changed_by, "note": a.note}


def _names(db: Session, ids: set[int]) -> dict[int, str]:
    return {u.id: u.username for u in db.scalars(select(AppUser).where(AppUser.id.in_(ids)))} if ids else {}


@router.get("")
def list_supervisors(domain_id: int | None = None, db: Session = Depends(get_db),
                     user: AppUser = Depends(require("supervisor.view"))):
    """Supervisors that currently have employees in this domain, with counts."""
    s = domain_for(db, user, domain_id)
    rows = db.execute(select(SupervisorAssignment.supervisor_id, func.count())
                      .where(SupervisorAssignment.effective_to.is_(None), SupervisorAssignment.domain_id == s.id)
                      .group_by(SupervisorAssignment.supervisor_id)).all()
    names = _names(db, {r[0] for r in rows})
    return [{"supervisor_id": sid, "supervisor": names.get(sid, ""), "employees": n} for sid, n in rows]


@router.get("/candidates")
def candidates(domain_id: int | None = None, db: Session = Depends(get_db),
               user: AppUser = Depends(require_any("supervisor.manage", "request.create", "ad.user.create"))):
    """The users who can be chosen as a supervisor in this domain."""
    s = domain_for(db, user, domain_id)
    return [{"id": u.id, "username": u.username, "full_name": u.full_name} for u in supervision.eligible(db, s.id)]


@router.get("/by-supervisor/{supervisor_id}")
def employees_of(supervisor_id: int, domain_id: int | None = None, db: Session = Depends(get_db),
                 user: AppUser = Depends(require("supervisor.view"))):
    s = domain_for(db, user, domain_id)
    # A supervisor sees only their own list; administrators with supervisor.manage see anyone's.
    if supervisor_id != user.id and "supervisor.manage" not in user_permissions(user):
        raise HTTPException(403, "You can only view your own employees.")
    name = _names(db, {supervisor_id}).get(supervisor_id, "")
    return [_row(a, name) for a in supervision.employees_of(db, supervisor_id, s.id)]


@router.get("/by-employee/{sam}")
def supervisor_of(sam: str, domain_id: int | None = None, db: Session = Depends(get_db),
                  user: AppUser = Depends(require("supervisor.view"))):
    s = domain_for(db, user, domain_id)
    cur = supervision.current_for_employee(db, s.id, sam)
    if not cur:
        return {"current": None}
    if cur.supervisor_id != user.id and "supervisor.manage" not in user_permissions(user) \
            and "audit.view" not in user_permissions(user):
        raise HTTPException(404, "No assignment found.")
    return {"current": _row(cur, _names(db, {cur.supervisor_id}).get(cur.supervisor_id, ""))}


@router.get("/history/{sam}")
def history(sam: str, domain_id: int | None = None, db: Session = Depends(get_db),
            user: AppUser = Depends(require_any("supervisor.manage", "audit.view"))):
    s = domain_for(db, user, domain_id)
    rows = db.scalars(select(SupervisorAssignment).where(SupervisorAssignment.domain_id == s.id,
                                                         func.lower(SupervisorAssignment.employee_sam) == sam.lower())
                      .order_by(SupervisorAssignment.id.desc())).all()
    names = _names(db, {r.supervisor_id for r in rows})
    return [_row(r, names.get(r.supervisor_id, "")) for r in rows]


class AssignIn(BaseModel):
    employee_sam: str = Field(min_length=1, max_length=20)
    supervisor_id: int
    note: str = Field("", max_length=255)


@router.post("", status_code=201)
def assign(body: AssignIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
           user: AppUser = Depends(require("supervisor.manage"))):
    name = guid = ""
    s = domain_for(db, user, domain_id)
    if body.supervisor_id not in {u.id for u in supervision.eligible(db, s.id)}:
        raise HTTPException(422, "This user cannot be a supervisor in this domain.")
    try:
        with directory_for(db, s) as d:
            emp = d.find_by_sam(body.employee_sam.strip())
        if not emp:
            raise HTTPException(404, "Employee not found in AD.")
        name, guid = emp.display_name, emp.guid
        row = supervision.assign(db, user, domain_id=s.id, employee_sam=emp.sam, supervisor_id=body.supervisor_id,
                                 employee_name=name, employee_guid=guid, note=body.note)
        db.commit()
    except DirectoryError as e:
        raise HTTPException(502, f"Active Directory: {e}")
    except workflow.WorkflowError as e:
        db.rollback()
        raise HTTPException(e.status, e.message)
    audit(user, "supervisor.assign", "user", row.employee_sam, {"supervisor_id": body.supervisor_id},
          ip=client_ip(request))
    return _row(row, _names(db, {row.supervisor_id}).get(row.supervisor_id, ""))


@router.delete("/by-employee/{sam}")
def unassign(sam: str, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
             user: AppUser = Depends(require("supervisor.manage"))):
    s = domain_for(db, user, domain_id)
    try:
        supervision.unassign(db, user, s.id, sam)
        db.commit()
    except workflow.WorkflowError as e:
        raise HTTPException(e.status, e.message)
    audit(user, "supervisor.unassign", "user", sam, ip=client_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ bulk assignment
UNASSIGNED_LIMIT = 500


def _without_supervisor(db: Session, domain_id: int, user: AppUser) -> list[DirectoryUser]:
    """Enabled accounts in the synchronised directory (within the caller's OU scope) that have no supervisor."""
    assigned = {sam.lower() for sam in db.scalars(select(SupervisorAssignment.employee_sam).where(
        SupervisorAssignment.domain_id == domain_id, SupervisorAssignment.effective_to.is_(None)))}
    q = select(DirectoryUser).where(DirectoryUser.domain_id == domain_id, DirectoryUser.deleted_at.is_(None),
                                    DirectoryUser.enabled.is_(True)).order_by(DirectoryUser.display_name)
    return [u for u in db.scalars(reports.scope_filter(q, user)) if u.sam.lower() not in assigned]


@router.get("/unassigned")
def unassigned(q: str = Query("", max_length=128), department: str | None = Query(None, max_length=256),
               domain_id: int | None = None, db: Session = Depends(get_db),
               user: AppUser = Depends(require("supervisor.manage"))):
    s = domain_for(db, user, domain_id)
    users = _without_supervisor(db, s.id, user)
    departments = sorted({u.department for u in users}, key=str.lower)
    needle = q.strip().lower()
    if needle:
        users = [u for u in users if needle in f"{u.display_name} {u.sam} {u.title} {u.dn}".lower()]
    if department is not None:
        users = [u for u in users if u.department == department]
    return {"synced_at": reports.last_sync(db, s.id), "total": len(users), "departments": departments,
            "rows": [{"sam": u.sam, "name": u.display_name, "department": u.department, "title": u.title}
                     for u in users[:UNASSIGNED_LIMIT]]}


class BulkAssignIn(BaseModel):
    employee_sams: list[str] = Field(min_length=1, max_length=UNASSIGNED_LIMIT)
    supervisor_id: int


@router.post("/bulk")
def assign_bulk(body: BulkAssignIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                user: AppUser = Depends(require("supervisor.manage"))):
    """Gives a supervisor to people who have none. Existing assignments are never replaced here."""
    s = domain_for(db, user, domain_id)
    if body.supervisor_id not in {u.id for u in supervision.eligible(db, s.id)}:
        raise HTTPException(422, "This user cannot be a supervisor in this domain.")
    free = {u.sam.lower(): u for u in _without_supervisor(db, s.id, user)}
    assigned, skipped = [], []
    for sam in dict.fromkeys(x.strip().lower() for x in body.employee_sams):
        emp = free.get(sam)
        if not emp:
            skipped.append({"sam": sam, "reason": "Not found, disabled, or already has a supervisor."})
            continue
        try:
            supervision.assign(db, user, domain_id=s.id, employee_sam=emp.sam, supervisor_id=body.supervisor_id,
                               employee_name=emp.display_name, employee_guid=emp.guid, note="Bulk assignment")
            assigned.append(emp.sam)
        except workflow.WorkflowError as e:  # checked before anything is written
            skipped.append({"sam": emp.sam, "reason": e.message})
    db.commit()
    for sam in assigned:
        audit(user, "supervisor.assign", "user", sam, {"supervisor_id": body.supervisor_id, "bulk": True},
              ip=client_ip(request))
    return {"assigned": len(assigned), "skipped": skipped}


# ---------------------------------------------------------------------------
class ResetIn(BaseModel):
    sam: str = Field(min_length=1, max_length=20)
    scope: str = Field("supervisor", pattern="^(supervisor|monitoring)$")


@reset_router.get("/employees")
def my_employees(domain_id: int | None = None, db: Session = Depends(get_db),
                 user: AppUser = Depends(require("password.reset.assigned"))):
    s = domain_for(db, user, domain_id)
    return [{"employee_sam": a.employee_sam, "employee_name": a.employee_name}
            for a in supervision.employees_of(db, user.id, s.id)]


@reset_router.post("")
def reset(body: ResetIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
          user: AppUser = Depends(require_any("password.reset.assigned", "password.reset.monitoring"))):
    """The response never contains the password; it goes to the requester's e-mail only."""
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            log = password_reset.reset(db, d, user, s.id, body.sam.strip(), body.scope, ip=client_ip(request))
    except workflow.WorkflowError as e:
        raise HTTPException(e.status, e.message)
    except DirectoryError as e:
        raise HTTPException(502, f"Active Directory: {e}")
    if log.delivery_result != "sent":
        raise HTTPException(502, "The password was reset but the e-mail could not be delivered. "
                                 "Reset again once e-mail delivery works.")
    return {"ok": True, "delivered_to": log.delivered_to, "target": log.target_sam}


@reset_router.get("/history")
def reset_history(page: int = Query(1, ge=1), domain_id: int | None = None, db: Session = Depends(get_db),
                  user: AppUser = Depends(require_any("audit.view", "password.reset.assigned",
                                                      "password.reset.monitoring"))):
    s = domain_for(db, user, domain_id)
    stmt = select(PasswordResetLog).where(PasswordResetLog.domain_id == s.id)
    if "audit.view" not in user_permissions(user):
        stmt = stmt.where(PasswordResetLog.requester_id == user.id)
    rows = db.scalars(stmt.order_by(PasswordResetLog.id.desc()).offset((page - 1) * 50).limit(50)).all()
    return [{"id": r.id, "requester": r.requester_name, "scope": r.scope, "target": r.target_sam,
             "domain_id": r.domain_id, "delivered_to": r.delivered_to, "reset": r.reset_result, "delivery": r.delivery_result,
             "at": r.created_at} for r in rows]
