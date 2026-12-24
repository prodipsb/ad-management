"""PowerShell worker: the pull API the Windows agent calls (bearer token) and the admin API that manages it."""

import asyncio
import json
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.clock import utcnow
from app.core.deps import client_ip, require
from app.core.domains import domain_for
from app.db import SessionLocal, get_db
from app.models import AdJob, AdSettings, AdWorker, AppUser, SecurityEvent
from app.services import alerts as alert_svc
from app.services import worker_queue as q
from app.services.audit import audit

router = APIRouter(prefix="/worker", tags=["ad worker"])
admin_router = APIRouter(prefix="/admin/workers", tags=["ad worker admin"])

LONG_POLL_SECONDS = 20
MAX_RESULT_BYTES = 20_000


# --------------------------------------------------------------------------- worker side
def _bearer(authorization: str | None) -> str:
    if authorization and authorization[:7].lower() == "bearer ":
        return authorization[7:].strip()
    return ""


def worker_auth(request: Request, authorization: str | None = Header(None), db: Session = Depends(get_db)) -> AdWorker:
    w = q.authenticate(db, _bearer(authorization))
    if not w:
        audit(None, "worker.auth_failed", "worker", "", ip=client_ip(request), result="failure",
              actor_username="worker:unknown")
        raise HTTPException(401, "Invalid worker token.", headers={"WWW-Authenticate": "Bearer"})
    dom = db.get(AdSettings, w.domain_id)
    if not dom or not dom.is_active:
        raise HTTPException(409, "The worker's domain is disabled.")
    w.last_seen_at = utcnow()
    w.last_seen_ip = client_ip(request)[:64]
    db.commit()
    return w


class Beat(BaseModel):
    version: str = Field("", max_length=32)
    host: str = Field("", max_length=128)


@router.post("/heartbeat")
def heartbeat(body: Beat, w: AdWorker = Depends(worker_auth), db: Session = Depends(get_db)):
    w.version, w.host = body.version, body.host
    db.commit()
    dom = db.get(AdSettings, w.domain_id)
    return {"worker": w.name, "domain": dom.name, "write_mode": dom.write_mode,
            "object_class": dom.object_class, "login_prefix": dom.login_prefix,
            "event_collection": dom.event_collection, "event_ids": sorted(alert_svc.EVENT_IDS)}


@router.get("/events/cursor")
def events_cursor(source_host: str = Query(max_length=128), w: AdWorker = Depends(worker_auth),
                  db: Session = Depends(get_db)):
    """Highest record id already stored for a source DC. The worker keeps no state of its own: this is the bookmark."""
    rid = alert_svc.cursor(db, w.domain_id, source_host.lower())
    when = db.scalar(select(SecurityEvent.occurred_at).where(
        SecurityEvent.domain_id == w.domain_id, SecurityEvent.source_host == source_host.lower(),
        SecurityEvent.record_id == rid)) if rid is not None else None
    return {"record_id": rid, "occurred_at": when.isoformat() + "Z" if when else None}


class EventIn(BaseModel):
    record_id: int
    event_id: int
    time: str = Field(max_length=40)
    actor: str = Field("", max_length=128)
    target: str = Field("", max_length=128)
    group: str = Field("", max_length=256)
    member_dn: str = Field("", max_length=512)
    source_ip: str = Field("", max_length=64)
    workstation: str = Field("", max_length=128)
    detail: str = Field("", max_length=256)


class EventBatch(BaseModel):
    source_host: str = Field(max_length=128)
    events: list[EventIn] = Field(default_factory=list, max_length=500)
    error: str = Field("", max_length=300)  # why the collector could not read the log, if it could not


@router.post("/events")
def post_events(body: EventBatch, w: AdWorker = Depends(worker_auth), db: Session = Depends(get_db)):
    """An empty batch is a valid 'collector is alive' signal."""
    dom = db.get(AdSettings, w.domain_id)
    w.events_polled_at, w.events_error = utcnow(), body.error
    db.commit()
    if not dom.event_collection:
        return {"accepted": 0, "duplicates": 0, "rejected": 0, "alerts": 0, "collecting": False}
    res = alert_svc.ingest(db, dom, body.source_host, [e.model_dump() for e in body.events])
    return {**res, "collecting": True}


def _claim_once(worker_id: int):
    with SessionLocal() as db:
        w = db.get(AdWorker, worker_id)
        if not w or not w.is_active:
            return "revoked"
        got = q.claim(db, w)
        if not got:
            return None
        job, password = got
        if job.has_secret and password is None:
            # The secret expired: running without it is impossible, so fail the job now.
            from sqlalchemy import update
            db.execute(update(AdJob).where(AdJob.id == job.id, AdJob.status == "claimed").values(
                status="failed", error="The one-time password was no longer available.", finished_at=utcnow()))
            db.commit()
            return None
        return {"id": job.id, "op": job.op, "payload": job.payload, "password": password}


@router.post("/claim")
async def claim(request: Request, w: AdWorker = Depends(worker_auth)):
    """Long poll: returns a job as soon as one is queued, or {"job": null} after ~20 s."""
    worker_id = w.id
    deadline = asyncio.get_event_loop().time() + LONG_POLL_SECONDS
    while True:
        # A worker that restarted or lost its connection must not leave a poll behind that claims a job nobody
        # will ever receive.
        if await request.is_disconnected():
            return {"job": None}
        got = await run_in_threadpool(_claim_once, worker_id)
        if got == "revoked":
            raise HTTPException(401, "This worker has been disabled.")
        if got:
            return {"job": got}
        if asyncio.get_event_loop().time() >= deadline:
            return {"job": None}
        await asyncio.sleep(1)


@router.post("/jobs/{job_id}/ack")
def ack_job(job_id: int, w: AdWorker = Depends(worker_auth), db: Session = Depends(get_db)):
    """Called once, right after the worker has received a job and before it changes anything."""
    if not q.ack(db, w, job_id):
        raise HTTPException(409, "This job is no longer yours to run.")
    return {"ok": True}


class ResultIn(BaseModel):
    ok: bool
    result: dict | None = None
    error: str | None = Field(None, max_length=2000)


_AUDIT_ACTION = {"create_user": "worker.ad.create_user", "set_enabled": "worker.ad.set_enabled",
                 "unlock": "worker.ad.unlock", "reset_password": "worker.ad.reset_password",
                 "add_to_group": "worker.ad.add_to_group", "remove_from_group": "worker.ad.remove_from_group",
                 "create_group": "worker.ad.create_group", "update_group": "worker.ad.update_group",
                 "delete_group": "worker.ad.delete_group"}


@router.post("/jobs/{job_id}/result")
def post_result(job_id: int, body: ResultIn, request: Request, w: AdWorker = Depends(worker_auth),
                db: Session = Depends(get_db)):
    if body.result is not None and len(json.dumps(body.result)) > MAX_RESULT_BYTES:
        raise HTTPException(413, "Result too large.")
    job = db.get(AdJob, job_id)
    if not job or job.claimed_by != w.id:
        raise HTTPException(404, "Job not found.")  # same answer for unknown and for somebody else's job
    if body.ok and job.op == "create_user" and not (body.result or {}).get("dn"):
        raise HTTPException(422, "create_user results must include the DN.")
    if not q.complete(db, w, job_id, body.ok, body.result, body.error):
        raise HTTPException(409, "This job is no longer awaiting a result.")
    target = (job.payload or {}).get("sam") or (job.payload or {}).get("guid") \
        or (job.payload or {}).get("group_dn") or (job.payload or {}).get("name", "")
    audit(None, _AUDIT_ACTION.get(job.op, "worker.ad." + job.op), "ad_job", f"{job.id}:{target}",
          {"worker": w.name, "domain_id": job.domain_id}, result="success" if body.ok else "failure",
          message=None if body.ok else (body.error or "")[:500], ip=client_ip(request),
          actor_username=f"worker:{w.name}", domain_id=job.domain_id)
    return {"ok": True}


# --------------------------------------------------------------------------- admin side
def _worker_out(w: AdWorker) -> dict:
    return {"id": w.id, "name": w.name, "domain_id": w.domain_id, "is_active": w.is_active,
            "token_hint": w.token_hint, "last_seen_at": w.last_seen_at, "last_seen_ip": w.last_seen_ip,
            "version": w.version, "host": w.host, "created_by": w.created_by, "created_at": w.created_at}


@admin_router.get("")
def list_workers(domain_id: int | None = None, db: Session = Depends(get_db),
                 user: AppUser = Depends(require("worker.manage"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    ws = db.scalars(select(AdWorker).where(AdWorker.domain_id == s.id).order_by(AdWorker.name)).all()
    return {"domain": {"id": s.id, "name": s.name, "write_mode": s.write_mode, "mode": s.mode},
            "online": q.worker_online(db, s.id), "workers": [_worker_out(w) for w in ws]}


class WorkerIn(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{1,62}$")


@admin_router.post("", status_code=201)
def create_worker(body: WorkerIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                  actor: AppUser = Depends(require("worker.manage"))):
    s = domain_for(db, actor, domain_id, allow_inactive=True)
    if db.scalar(select(AdWorker.id).where(AdWorker.name == body.name)):
        raise HTTPException(409, "A worker with this name already exists.")
    token, digest, hint = q.new_token()
    w = AdWorker(name=body.name, domain_id=s.id, token_hash=digest, token_hint=hint, created_by=actor.username)
    db.add(w)
    db.commit()
    audit(actor, "worker.create", "worker", w.name, {"domain": s.name}, ip=client_ip(request))
    return {**_worker_out(w), "token": token}  # the only time the token is visible


def _own(db: Session, actor: AppUser, worker_id: int) -> AdWorker:
    w = db.get(AdWorker, worker_id)
    if not w:
        raise HTTPException(404, "Worker not found.")
    domain_for(db, actor, w.domain_id, allow_inactive=True)  # 404 if the actor cannot see that domain
    return w


@admin_router.post("/{worker_id}/rotate")
def rotate(worker_id: int, request: Request, db: Session = Depends(get_db),
           actor: AppUser = Depends(require("worker.manage"))):
    w = _own(db, actor, worker_id)
    token, digest, hint = q.new_token()
    w.token_hash, w.token_hint = digest, hint  # the old token stops working immediately
    db.commit()
    audit(actor, "worker.rotate", "worker", w.name, ip=client_ip(request))
    return {**_worker_out(w), "token": token}


class WorkerPatch(BaseModel):
    is_active: bool


@admin_router.patch("/{worker_id}")
def patch_worker(worker_id: int, body: WorkerPatch, request: Request, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("worker.manage"))):
    w = _own(db, actor, worker_id)
    w.is_active = body.is_active
    db.commit()
    audit(actor, "worker.enable" if body.is_active else "worker.disable", "worker", w.name, ip=client_ip(request))
    return _worker_out(w)


@admin_router.delete("/{worker_id}")
def delete_worker(worker_id: int, request: Request, db: Session = Depends(get_db),
                  actor: AppUser = Depends(require("worker.manage"))):
    w = _own(db, actor, worker_id)
    dom = db.get(AdSettings, w.domain_id)
    if dom.write_mode == "worker":
        others = db.scalar(select(AdWorker.id).where(AdWorker.domain_id == dom.id, AdWorker.id != w.id,
                                                     AdWorker.is_active.is_(True)).limit(1))
        if not others:
            raise HTTPException(409, "This is the domain's only active worker and writes run through it. "
                                     "Switch the domain back to direct LDAP writes first.")
    name = w.name
    db.delete(w)
    db.commit()
    audit(actor, "worker.delete", "worker", name, ip=client_ip(request))
    return {"ok": True}


class ModeIn(BaseModel):
    write_mode: str = Field(pattern="^(ldap|worker)$")


@admin_router.put("/mode")
def set_mode(body: ModeIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
             actor: AppUser = Depends(require("worker.manage"))):
    s = domain_for(db, actor, domain_id, allow_inactive=True)
    if body.write_mode == "worker":
        if s.mode != "ldap":
            raise HTTPException(409, "Only LDAP domains can use a worker (mock domains have no AD to write to).")
        if not q.worker_online(db, s.id):
            raise HTTPException(409, "No active worker has contacted the server in the last 10 minutes. "
                                     "Install and start a worker first, then switch.")
    before = s.write_mode
    s.write_mode = body.write_mode
    db.commit()
    audit(actor, "worker.write_mode", "domain", s.name, {"from": before, "to": body.write_mode}, ip=client_ip(request))
    return {"domain_id": s.id, "write_mode": s.write_mode}


@admin_router.get("/jobs")
def jobs(domain_id: int | None = None, status: str | None = None, limit: int = Query(50, ge=1, le=200),
         db: Session = Depends(get_db), user: AppUser = Depends(require("worker.manage"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    stmt = select(AdJob).where(AdJob.domain_id == s.id)
    if status:
        stmt = stmt.where(AdJob.status == status)
    rows = db.scalars(stmt.order_by(AdJob.id.desc()).limit(limit)).all()
    names = {w.id: w.name for w in db.scalars(select(AdWorker).where(AdWorker.domain_id == s.id))}
    return [{"id": j.id, "op": j.op, "status": j.status, "worker": names.get(j.claimed_by or 0, ""),
             "target": (j.payload or {}).get("sam") or (j.payload or {}).get("guid", ""),
             "error": j.error, "created_at": j.created_at, "finished_at": j.finished_at} for j in rows]
