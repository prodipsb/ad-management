"""Managed AD domains. Each domain has its own connection, naming rules and write-validation gate."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.misc import FIELDS, AdSettingsIn, _settings_out
from app.core.deps import client_ip, get_active_user, require
from app.core.domains import accessible_domains, domain_for
from app.core.security import encrypt
from app.db import get_db
from app.models import (
    AdSettings,
    AppUser,
    ImportJob,
    PasswordResetLog,
    ProvisionRequest,
    SupervisorAssignment,
)
from app.services.audit import audit

router = APIRouter(prefix="/domains", tags=["domains"])

NAME = r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,62}$"


def _brief(s: AdSettings) -> dict:
    return {"id": s.id, "name": s.name, "is_default": s.is_default, "is_active": s.is_active, "mode": s.mode,
            "base_dn": s.base_dn, "upn_suffix": s.upn_suffix, "writes_validated": s.inetorg_validated}


@router.get("")
def list_domains(include_inactive: bool = False, db: Session = Depends(get_db),
                 user: AppUser = Depends(get_active_user)):
    """The domains the caller may work in (for the domain switcher)."""
    return [_brief(s) for s in accessible_domains(db, user, include_inactive=include_inactive)]


class DomainIn(AdSettingsIn):
    name: str = Field(pattern=NAME)


@router.post("", status_code=201)
def create_domain(body: DomainIn, request: Request, db: Session = Depends(get_db),
                  actor: AppUser = Depends(require("domain.manage"))):
    if len(body.login_prefix) + body.username_max_len > 20:
        raise HTTPException(400, "Login prefix + max username length must not exceed 20 (AD sAMAccountName limit).")
    if db.scalar(select(AdSettings).where(func.lower(AdSettings.name) == body.name.lower())):
        raise HTTPException(409, "A domain with this name already exists.")
    clash = db.scalar(select(AdSettings).where(
        func.lower(AdSettings.base_dn) == body.base_dn.lower(), AdSettings.mode == body.mode,
        AdSettings.hosts == body.hosts))
    if clash and body.mode == "ldap":
        raise HTTPException(409, f"'{clash.name}' already uses this server and base DN.")
    s = AdSettings(name=body.name, is_default=False, is_active=True,
                   **{f: getattr(body, f) for f in FIELDS})
    if body.bind_password:
        s.bind_password_enc = encrypt(body.bind_password)
    # A new domain never inherits another domain's write release: it must be validated on its own.
    s.inetorg_validated = False
    db.add(s)
    db.commit()
    audit(actor, "domain.create", "domain", s.name, {"mode": s.mode, "base_dn": s.base_dn}, ip=client_ip(request))
    return _settings_out(s)


class DomainPatch(BaseModel):
    name: str | None = Field(None, pattern=NAME)
    is_active: bool | None = None


@router.patch("/{domain_id}")
def patch_domain(domain_id: int, body: DomainPatch, request: Request, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("domain.manage"))):
    s = domain_for(db, actor, domain_id, allow_inactive=True)
    if body.name and body.name.lower() != s.name.lower():
        if db.scalar(select(AdSettings).where(func.lower(AdSettings.name) == body.name.lower())):
            raise HTTPException(409, "A domain with this name already exists.")
    if body.is_active is False and s.is_default:
        raise HTTPException(409, "The default domain cannot be disabled. Make another domain the default first.")
    before = {"name": s.name, "is_active": s.is_active}
    if body.name:
        s.name = body.name
    if body.is_active is not None:
        s.is_active = body.is_active
    db.commit()
    audit(actor, "domain.update", "domain", s.name, {"from": before, "to": {"name": s.name, "is_active": s.is_active}},
          ip=client_ip(request))
    return _settings_out(s)


@router.post("/{domain_id}/default")
def make_default(domain_id: int, request: Request, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("domain.manage"))):
    s = domain_for(db, actor, domain_id)  # must be active
    for other in db.scalars(select(AdSettings).where(AdSettings.is_default.is_(True))):
        other.is_default = False
    s.is_default = True
    db.commit()
    audit(actor, "domain.default", "domain", s.name, ip=client_ip(request))
    return _settings_out(s)


@router.delete("/{domain_id}")
def delete_domain(domain_id: int, request: Request, db: Session = Depends(get_db),
                  actor: AppUser = Depends(require("domain.manage"))):
    """Only a domain nothing has ever used can be removed; otherwise disable it (history must stay intact)."""
    s = domain_for(db, actor, domain_id, allow_inactive=True)
    if s.is_default:
        raise HTTPException(409, "The default domain cannot be removed.")
    for model in (ProvisionRequest, ImportJob, SupervisorAssignment, PasswordResetLog):
        if db.scalar(select(func.count()).select_from(model).where(model.domain_id == s.id)):
            raise HTTPException(409, "This domain has history (requests, imports, supervisors or resets). "
                                     "Disable it instead; removing it would destroy audit history.")
    name = s.name
    db.delete(s)
    db.commit()
    audit(actor, "domain.delete", "domain", name, ip=client_ip(request))
    return {"ok": True}
