"""Settings, templates, audit log and dashboard."""

import csv
import io
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import client_ip, get_active_user, require, require_any, user_permissions
from app.core.security import encrypt
from app.db import get_db
from app.core.domains import domain_for
from app.models import AdSettings, AppUser, AuditLog, MailSettings, UserTemplate
from app.services.ad import load_ad_settings, open_directory
from app.services.ad.base import DirectoryError
from app.services import dashboard as dashboard_svc
from app.services import mailer
from app.services.audit import audit

router = APIRouter(tags=["settings"])


# ------------------------------------------------------------------ AD settings
class AdSettingsIn(BaseModel):
    mode: str = Field(pattern="^(mock|ldap)$")
    hosts: str = ""
    port: int = Field(636, ge=1, le=65535)
    use_ssl: bool = True
    verify_cert: bool = True
    base_dn: str
    bind_dn: str = ""
    bind_password: str | None = None  # None/"" = keep current
    upn_suffix: str = ""
    mail_domain: str = ""
    default_ou: str = ""
    groups_ou: str = ""
    login_prefix: str = Field("genex.", max_length=32)
    username_max_len: int = Field(12, ge=1, le=20)
    username_min_len: int = Field(8, ge=1, le=20)
    enforce_min_len: bool = False
    display_separator: str = Field("", max_length=8)
    display_max_suffix: int = Field(9999, ge=1, le=99999)
    login_max_suffix: int = Field(999, ge=1, le=99999)


FIELDS = [f for f in AdSettingsIn.model_fields if f != "bind_password"]


def _settings_out(s: AdSettings) -> dict:
    return {**{f: getattr(s, f) for f in FIELDS}, "has_bind_password": bool(s.bind_password_enc),
            "updated_at": s.updated_at, "id": s.id, "name": s.name, "is_default": s.is_default,
            "is_active": s.is_active, "inetorg_validated": s.inetorg_validated}


@router.get("/settings/ad")
def get_ad_settings(domain_id: int | None = None, db: Session = Depends(get_db),
                    user: AppUser = Depends(require("settings.manage"))):
    return _settings_out(domain_for(db, user, domain_id, allow_inactive=True))


@router.put("/settings/ad")
def put_ad_settings(body: AdSettingsIn, request: Request, domain_id: int | None = None,
                    db: Session = Depends(get_db), actor: AppUser = Depends(require("settings.manage"))):
    if len(body.login_prefix) + body.username_max_len > 20:
        raise HTTPException(400, "Login prefix + max username length must not exceed 20 (AD sAMAccountName limit).")
    if body.mode == "ldap" and not body.use_ssl:
        # Allowed for read-only testing, but AD refuses password changes over plain LDAP.
        pass
    s = domain_for(db, actor, domain_id, allow_inactive=True)
    before = _settings_out(s)
    for f in FIELDS:
        setattr(s, f, getattr(body, f))
    if body.bind_password:
        s.bind_password_enc = encrypt(body.bind_password)
    db.commit()
    after = _settings_out(s)
    changed = {k: {"from": before[k], "to": after[k]} for k in FIELDS if before[k] != after[k]}
    changed["domain"] = s.name
    if body.bind_password:
        changed["bind_password"] = "changed"
    audit(actor, "settings.ad.update", "settings", "ad", changed, ip=client_ip(request))
    return after


@router.post("/settings/ad/test")
def test_ad(request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
            actor: AppUser = Depends(require("settings.manage"))):
    s = domain_for(db, actor, domain_id, allow_inactive=True)
    try:
        d = open_directory(s)
        try:
            message = d.test()
            ou_count = len(d.list_ous())
        finally:
            d.close()
    except DirectoryError as e:
        audit(actor, "settings.ad.test", "settings", "ad", result="failure", message=str(e), ip=client_ip(request))
        return {"ok": False, "message": str(e)}
    warning = None
    if s.mode == "ldap" and not s.use_ssl:
        warning = "Plain LDAP: searching works, but AD refuses to set passwords. Use LDAPS (port 636)."
    return {"ok": True, "message": f"{message} {ou_count} OUs visible.", "warning": warning}


# ------------------------------------------------------------------ templates
class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    ou_dn: str = ""
    groups: list[str] = []
    department: str = ""
    company: str = ""
    title: str = ""
    office: str = ""
    user_description: str = ""
    must_change_password: bool = True


def _tpl_out(t: UserTemplate) -> dict:
    a = t.attributes or {}
    return {
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "ou_dn": t.ou_dn,
        "groups": t.groups or [],
        "department": a.get("department", ""),
        "company": a.get("company", ""),
        "title": a.get("title", ""),
        "office": a.get("office", ""),
        "user_description": a.get("description", ""),
        "must_change_password": t.must_change_password,
    }


def _apply_tpl(t: UserTemplate, b: TemplateIn) -> None:
    t.name = b.name.strip()
    t.description = b.description
    t.ou_dn = b.ou_dn.strip()
    t.groups = [g.strip() for g in b.groups if g.strip()]
    t.attributes = {"department": b.department, "company": b.company, "title": b.title, "office": b.office,
                    "description": b.user_description}
    t.must_change_password = b.must_change_password


@router.get("/templates")
def list_templates(db: Session = Depends(get_db),
                   _=Depends(require_any("ad.user.create", "ad.import.create", "template.manage"))):
    return [_tpl_out(t) for t in db.scalars(select(UserTemplate).order_by(UserTemplate.name))]


@router.post("/templates")
def create_template(body: TemplateIn, request: Request, db: Session = Depends(get_db),
                    actor: AppUser = Depends(require("template.manage"))):
    if db.scalar(select(UserTemplate).where(UserTemplate.name == body.name.strip())):
        raise HTTPException(409, "A template with that name exists.")
    t = UserTemplate()
    _apply_tpl(t, body)
    db.add(t)
    db.commit()
    audit(actor, "template.create", "template", t.name, _tpl_out(t), ip=client_ip(request))
    return _tpl_out(t)


@router.put("/templates/{tid}")
def update_template(tid: int, body: TemplateIn, request: Request, db: Session = Depends(get_db),
                    actor: AppUser = Depends(require("template.manage"))):
    t = db.get(UserTemplate, tid)
    if not t:
        raise HTTPException(404, "Template not found.")
    if db.scalar(select(UserTemplate).where(UserTemplate.name == body.name.strip(), UserTemplate.id != tid)):
        raise HTTPException(409, "A template with that name exists.")
    _apply_tpl(t, body)
    db.commit()
    audit(actor, "template.update", "template", t.name, _tpl_out(t), ip=client_ip(request))
    return _tpl_out(t)


@router.delete("/templates/{tid}")
def delete_template(tid: int, request: Request, db: Session = Depends(get_db),
                    actor: AppUser = Depends(require("template.manage"))):
    t = db.get(UserTemplate, tid)
    if not t:
        raise HTTPException(404, "Template not found.")
    name = t.name
    db.delete(t)
    db.commit()
    audit(actor, "template.delete", "template", name, ip=client_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ audit
def _audit_query(actor: str | None, action: str | None, result: str | None, q: str | None,
                 date_from: datetime | None, date_to: datetime | None, domain_id: int | None = None):
    stmt = select(AuditLog)
    if domain_id is not None:
        stmt = stmt.where(AuditLog.domain_id == domain_id)
    if actor:
        stmt = stmt.where(AuditLog.actor_username == actor)
    if action:
        stmt = stmt.where(AuditLog.action.like(f"{action}%"))
    if result:
        stmt = stmt.where(AuditLog.result == result)
    if q:
        stmt = stmt.where(AuditLog.target.like(f"%{q}%"))
    if date_from:
        stmt = stmt.where(AuditLog.created_at >= date_from)
    if date_to:
        stmt = stmt.where(AuditLog.created_at < date_to)
    return stmt


def _audit_out(a: AuditLog) -> dict:
    return {"id": a.id, "created_at": a.created_at, "actor": a.actor_username, "ip": a.actor_ip, "action": a.action,
            "domain_id": a.domain_id, "target_type": a.target_type, "target": a.target, "details": a.details, "result": a.result,
            "message": a.message}


@router.get("/audit")
def list_audit(actor: str | None = None, action: str | None = None, result: str | None = None, q: str | None = None,
               date_from: datetime | None = None, date_to: datetime | None = None,
               domain_id: int | None = None, page: int = Query(1, ge=1), size: int = Query(50, le=500),
               db: Session = Depends(get_db), _=Depends(require("audit.view"))):
    stmt = _audit_query(actor, action, result, q, date_from, date_to, domain_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(stmt.order_by(AuditLog.id.desc()).offset((page - 1) * size).limit(size)).all()
    return {"total": total, "page": page, "size": size, "items": [_audit_out(a) for a in items]}


@router.get("/audit/export")
def export_audit(actor: str | None = None, action: str | None = None, result: str | None = None,
                 q: str | None = None, date_from: datetime | None = None, date_to: datetime | None = None,
                 domain_id: int | None = None, db: Session = Depends(get_db), _=Depends(require("audit.view"))):
    from app.services.imports import _safe

    stmt = _audit_query(actor, action, result, q, date_from, date_to, domain_id).order_by(AuditLog.id.desc()).limit(50000)
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL)
    w.writerow(["Time (UTC)", "Domain ID", "Actor", "IP", "Action", "Target type", "Target", "Result", "Message", "Details"])
    for a in db.scalars(stmt):
        w.writerow([_safe(v) for v in [a.created_at, a.domain_id or "", a.actor_username, a.actor_ip, a.action, a.target_type, a.target,
                                       a.result, a.message or "", a.details]])
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'})


# ------------------------------------------------------------------ dashboard
@router.get("/dashboard")
def dashboard(domain_id: int | None = None, days: int = Query(30, ge=7, le=90), db: Session = Depends(get_db),
              user: AppUser = Depends(get_active_user)):
    s = domain_for(db, user, domain_id)
    out = {"domain": {"id": s.id, "name": s.name}, "ad_mode": s.mode, "recent_activity": None,
           **dashboard_svc.build(db, s, user, days)}
    if "audit.view" in user_permissions(user):
        out["recent_activity"] = [_audit_out(a) for a in db.scalars(
            select(AuditLog).where(AuditLog.domain_id == s.id).order_by(AuditLog.id.desc()).limit(8))]
    return out


# ------------------------------------------------------------------ mail (SMTP) settings
class MailSettingsIn(BaseModel):
    host: str = Field("", max_length=255)  # empty = use the SMTP_* environment variables
    port: int = Field(587, ge=1, le=65535)
    tls_mode: str = Field("starttls", pattern="^(starttls|ssl)$")
    username: str = Field("", max_length=255)
    password: str | None = Field(None, max_length=512)  # None/"" = keep current
    sender: str = Field("", max_length=255)


class MailTestIn(BaseModel):
    to: str = Field(min_length=3, max_length=255, pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+$")


def _mail_out() -> dict:
    c = mailer.config()
    return {"host": c.host, "port": c.port, "tls_mode": c.tls_mode, "username": c.username, "sender": c.sender,
            "has_password": bool(c.password), "source": c.source, "configured": bool(c.host and c.sender)}


@router.get("/settings/mail")
def get_mail_settings(user: AppUser = Depends(require("settings.manage"))):
    return _mail_out()


@router.put("/settings/mail")
def put_mail_settings(body: MailSettingsIn, request: Request, db: Session = Depends(get_db),
                      actor: AppUser = Depends(require("settings.manage"))):
    host, sender = body.host.strip(), body.sender.strip()
    if host and not sender:
        raise HTTPException(422, "Enter the sender address.")
    row = db.scalar(select(MailSettings)) or MailSettings()
    # A stored password must not be sent to a server it was not entered for.
    if row.password_enc and not body.password and body.username.strip() \
            and (host, body.port) != (row.host, row.port):
        raise HTTPException(422, "Enter the password again when changing the server or port.")
    row.host, row.port, row.tls_mode, row.sender = host, body.port, body.tls_mode, sender
    row.username = body.username.strip()
    if body.password:
        row.password_enc = encrypt(body.password)
    if not row.username or not host:
        row.password_enc = None
    db.add(row)
    db.commit()
    audit(actor, "settings.mail.update", "settings", "mail",
          {"host": host, "port": body.port, "sender": sender, "password_changed": bool(body.password)},
          ip=client_ip(request))
    return _mail_out()


@router.post("/settings/mail/test")
def test_mail_settings(body: MailTestIn, request: Request, actor: AppUser = Depends(require("settings.manage"))):
    try:
        mailer.send(body.to, "AD User Manager test e-mail", "Your mail settings work.\n")
        ok, message = True, f"Test e-mail sent to {body.to}."
    except mailer.MailError as e:
        ok, message = False, str(e)
    audit(actor, "settings.mail.test", "settings", body.to, result="success" if ok else "failure",
          ip=client_ip(request))
    return {"ok": ok, "message": message}
