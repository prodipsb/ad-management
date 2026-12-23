"""Alerts and the Windows security events behind them."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.deps import client_ip, require
from app.core.domains import domain_for
from app.db import get_db
from app.models import AdWorker, Alert, AppUser, SecurityEvent
from app.services import alerts as svc
from app.services import mailer
from app.services.audit import audit

router = APIRouter(prefix="/alerts", tags=["alerts"])


def _alert_out(a: Alert) -> dict:
    return {"id": a.id, "rule": a.rule, "severity": a.severity, "title": a.title, "detail": a.detail, "subject": a.subject,
            "status": a.status, "occurrences": a.occurrences, "first_seen_at": a.first_seen_at, "last_seen_at": a.last_seen_at,
            "notified": a.notified_at is not None, "handled_by": a.handled_by, "handled_at": a.handled_at, "note": a.note}


@router.get("")
def list_alerts(domain_id: int | None = None, status: str = Query("active", pattern="^(active|open|acknowledged|resolved|all)$"),
                limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db),
                user: AppUser = Depends(require("alert.view"))):
    s = domain_for(db, user, domain_id)
    q = select(Alert).where(Alert.domain_id == s.id)
    if status == "active":
        q = q.where(Alert.status.in_(("open", "acknowledged")))
    elif status != "all":
        q = q.where(Alert.status == status)
    order = func.field(Alert.severity, "high", "medium", "low") if db.bind.dialect.name == "mysql" else Alert.severity
    rows = db.scalars(q.order_by(order, Alert.last_seen_at.desc()).limit(limit)).all()
    return {"counts": svc.open_counts(db, s.id), "alerts": [_alert_out(a) for a in rows]}


class Handle(BaseModel):
    note: str = Field("", max_length=500)


def _handle(alert_id: int, status: str, body: Handle, request: Request, db: Session, user: AppUser):
    a = db.get(Alert, alert_id)
    if not a:
        raise HTTPException(404, "Alert not found.")
    domain_for(db, user, a.domain_id, allow_inactive=True)  # 404 for domains the caller cannot use
    if a.status == "resolved":
        raise HTTPException(409, "This alert is already resolved.")
    a.status, a.handled_by, a.handled_at, a.note = status, user.username, utcnow(), body.note
    db.commit()
    audit(user, f"alert.{status}", "alert", f"{a.id}:{a.rule}", {"subject": a.subject, "note": body.note}, ip=client_ip(request))
    return _alert_out(a)


@router.post("/{alert_id}/acknowledge")
def acknowledge(alert_id: int, body: Handle, request: Request, db: Session = Depends(get_db),
                user: AppUser = Depends(require("alert.manage"))):
    return _handle(alert_id, "acknowledged", body, request, db, user)


@router.post("/{alert_id}/resolve")
def resolve(alert_id: int, body: Handle, request: Request, db: Session = Depends(get_db),
            user: AppUser = Depends(require("alert.manage"))):
    return _handle(alert_id, "resolved", body, request, db, user)


@router.get("/events")
def events(domain_id: int | None = None, event_id: int | None = None, q: str = "", limit: int = Query(100, ge=1, le=500),
           db: Session = Depends(get_db), user: AppUser = Depends(require("alert.view"))):
    s = domain_for(db, user, domain_id)
    st = select(SecurityEvent).where(SecurityEvent.domain_id == s.id)
    if event_id:
        st = st.where(SecurityEvent.event_id == event_id)
    if q.strip():
        like = f"%{q.strip().lower()}%"
        st = st.where(or_(func.lower(SecurityEvent.target).like(like), func.lower(SecurityEvent.actor).like(like),
                          func.lower(SecurityEvent.group_name).like(like), func.lower(SecurityEvent.source_ip).like(like),
                          func.lower(SecurityEvent.workstation).like(like)))
    rows = db.scalars(st.order_by(SecurityEvent.occurred_at.desc(), SecurityEvent.id.desc()).limit(limit)).all()
    return [{"id": e.id, "event_id": e.event_id, "label": svc.EVENT_LABELS.get(e.event_id, ""), "occurred_at": e.occurred_at,
             "source_host": e.source_host, "actor": e.actor, "target": e.target, "group": e.group_name,
             "member_dn": e.member_dn, "source_ip": e.source_ip, "workstation": e.workstation, "detail": e.detail}
            for e in rows]


def _config_out(db: Session, s) -> dict:
    workers = db.scalars(select(AdWorker).where(AdWorker.domain_id == s.id, AdWorker.is_active.is_(True))).all()
    return {
        "event_collection": s.event_collection, "alert_emails": s.alert_emails, "expected_actors": s.alert_expected_actors,
        "mail_configured": mailer.enabled(),
        "rules": {k: {**svc.rule_config(s, k), "default": svc.RULES[k]} for k in svc.RULES},
        "collectors": [{"worker": w.name, "last_report": w.events_polled_at, "error": w.events_error} for w in workers],
    }


@router.get("/config")
def get_config(domain_id: int | None = None, db: Session = Depends(get_db), user: AppUser = Depends(require("alert.view"))):
    return _config_out(db, domain_for(db, user, domain_id, allow_inactive=True))


class ConfigIn(BaseModel):
    event_collection: bool | None = None
    alert_emails: str | None = Field(None, max_length=2000)
    expected_actors: str | None = Field(None, max_length=2000)
    rules: dict | None = None


@router.put("/config")
def put_config(body: ConfigIn, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
               user: AppUser = Depends(require("alert.manage"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    changes = {}
    if body.alert_emails is not None:
        rcpts = svc.split_list(body.alert_emails)
        bad = [r for r in rcpts if "@" not in r or " " in r or len(r) > 254]
        if bad:
            raise HTTPException(422, f"Not an e-mail address: {bad[0]}")
        s.alert_emails = ", ".join(rcpts)
        changes["alert_emails"] = len(rcpts)
    if body.expected_actors is not None:
        s.alert_expected_actors = ", ".join(svc.split_list(body.expected_actors))
        changes["expected_actors"] = len(svc.split_list(s.alert_expected_actors))
    if body.rules is not None:
        try:
            clean = svc.validate_config(body.rules)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        merged = dict(s.alert_config or {})
        for rule, over in clean.items():
            merged[rule] = {**(merged.get(rule) or {}), **over}
        s.alert_config = merged
        changes["rules"] = list(clean)
    if body.event_collection is not None:
        s.event_collection = body.event_collection
        changes["event_collection"] = body.event_collection
    db.commit()
    audit(user, "alert.config", "domain", s.name, changes, ip=client_ip(request))
    return _config_out(db, s)
