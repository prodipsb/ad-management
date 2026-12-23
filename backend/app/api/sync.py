"""Directory synchronisation: run history, schedule, and the synchronised (read-only) directory."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.deps import client_ip, require, user_ou_scopes
from app.core.domains import domain_for
from app.db import get_db
from app.models import AppUser, DirectoryGroup, DirectoryUser, SyncRun
from app.services import reports, sync
from app.services.audit import audit
from app.services.workflow import WorkflowError

router = APIRouter(prefix="/sync", tags=["directory sync"])


def _run_out(r: SyncRun, detail: bool = False) -> dict:
    out = {"id": r.id, "domain_id": r.domain_id, "trigger": r.trigger, "started_by": r.started_by,
           "force": r.force, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at,
           "users_seen": r.users_seen, "users_added": r.users_added, "users_changed": r.users_changed,
           "users_removed": r.users_removed, "groups_seen": r.groups_seen, "groups_added": r.groups_added,
           "groups_removed": r.groups_removed, "changes_total": r.changes_total, "error": r.error}
    if detail:
        out["changes"] = r.changes or []
    return out


_scope_filter = reports.scope_filter


@router.get("/summary")
def summary(domain_id: int | None = None, db: Session = Depends(get_db),
            user: AppUser = Depends(require("sync.view"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    base = select(func.count()).select_from(DirectoryUser).where(DirectoryUser.domain_id == s.id,
                                                                   DirectoryUser.deleted_at.is_(None))
    base = _scope_filter(base, user)
    last = db.scalar(select(SyncRun).where(SyncRun.domain_id == s.id).order_by(SyncRun.id.desc()).limit(1))
    last_ok = db.scalar(select(SyncRun).where(SyncRun.domain_id == s.id, SyncRun.status == "success")
                        .order_by(SyncRun.id.desc()).limit(1))
    return {
        "users": db.scalar(base), "enabled": db.scalar(base.where(DirectoryUser.enabled.is_(True))),
        "disabled": db.scalar(base.where(DirectoryUser.enabled.is_(False))),
        "locked": db.scalar(base.where(DirectoryUser.locked.is_(True))),
        "groups": db.scalar(select(func.count()).select_from(DirectoryGroup).where(
            DirectoryGroup.domain_id == s.id, DirectoryGroup.deleted_at.is_(None))),
        "last_run": _run_out(last) if last else None,
        "last_success_at": last_ok.finished_at if last_ok else None,
        "schedule": {"enabled": s.sync_enabled, "interval_minutes": s.sync_interval_minutes,
                     "next_due": sync.next_due(db, s)},
    }


@router.get("/runs")
def runs(domain_id: int | None = None, status: str = "", page: int = Query(1, ge=1),
         page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db),
         user: AppUser = Depends(require("sync.view"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    stmt = select(SyncRun).where(SyncRun.domain_id == s.id)
    if status:
        stmt = stmt.where(SyncRun.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(SyncRun.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "page": page, "items": [_run_out(r) for r in rows]}


@router.get("/runs/{run_id}")
def run_detail(run_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require("sync.view"))):
    r = db.get(SyncRun, run_id)
    if not r:
        raise HTTPException(404, "Run not found.")
    domain_for(db, user, r.domain_id, allow_inactive=True)  # 404 if the caller may not use that domain
    out = _run_out(r, detail=True)
    if user_ou_scopes(user) is not None:
        # Change entries name people; a scoped role must not read about accounts outside its scope.
        out["changes"] = []
        out["changes_hidden"] = True
    return out


class RunIn(BaseModel):
    force: bool = False


@router.post("/run", status_code=202)
async def run_now(body: RunIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                  user: AppUser = Depends(require("sync.manage"))):
    s = await run_in_threadpool(domain_for, db, user, domain_id)  # refuses a disabled domain
    try:
        run = await run_in_threadpool(sync.start_run, db, s.id, "manual", user.username, body.force)
    except WorkflowError as e:
        raise HTTPException(e.status, e.message)
    await request.app.state.arq.enqueue_job("sync_domain", run.id)
    audit(user, "sync.run", "domain", s.name, {"run": run.id, "force": body.force}, ip=client_ip(request),
          domain_id=s.id)
    return _run_out(run)


class ScheduleIn(BaseModel):
    enabled: bool
    interval_minutes: int = Field(60, ge=5, le=10080)


@router.put("/schedule")
def set_schedule(body: ScheduleIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                 user: AppUser = Depends(require("sync.manage"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    before = {"enabled": s.sync_enabled, "interval_minutes": s.sync_interval_minutes}
    s.sync_enabled, s.sync_interval_minutes = body.enabled, body.interval_minutes
    db.commit()
    audit(user, "sync.schedule", "domain", s.name, {"from": before, "to": body.model_dump()}, ip=client_ip(request))
    return {"enabled": s.sync_enabled, "interval_minutes": s.sync_interval_minutes, "next_due": sync.next_due(db, s)}


@router.get("/users")
def synced_users(domain_id: int | None = None, q: str = Query("", max_length=100), state: str = "",
                 page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                 db: Session = Depends(get_db), user: AppUser = Depends(require("sync.view"))):
    """state: enabled | disabled | locked | removed | '' (present in AD)."""
    s = domain_for(db, user, domain_id, allow_inactive=True)
    stmt = select(DirectoryUser).where(DirectoryUser.domain_id == s.id)
    if state == "removed":
        stmt = stmt.where(DirectoryUser.deleted_at.is_not(None))
    else:
        stmt = stmt.where(DirectoryUser.deleted_at.is_(None))
        if state == "enabled":
            stmt = stmt.where(DirectoryUser.enabled.is_(True))
        elif state == "disabled":
            stmt = stmt.where(DirectoryUser.enabled.is_(False))
        elif state == "locked":
            stmt = stmt.where(DirectoryUser.locked.is_(True))
    if q.strip():
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(or_(func.lower(DirectoryUser.sam).like(like), func.lower(DirectoryUser.display_name).like(like),
                              func.lower(DirectoryUser.mail).like(like)))
    stmt = _scope_filter(stmt, user)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(DirectoryUser.display_name).offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "page": page, "items": [
        {"guid": u.guid, "sam": u.sam, "display_name": u.display_name, "mail": u.mail, "dn": u.dn,
         "enabled": u.enabled, "locked": u.locked, "department": u.department, "title": u.title,
         "groups": [g.split(",", 1)[0].removeprefix("CN=") for g in (u.groups or [])],
         "last_logon": u.last_logon, "last_seen_at": u.last_seen_at, "removed_at": u.deleted_at} for u in rows]}
