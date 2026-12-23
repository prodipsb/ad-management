"""Application users, roles and permissions (RBAC)."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.deps import client_ip, require
from app.core.permissions import ADMIN_ROLE, PERMISSIONS
from app.core.security import generate_password, hash_password, password_policy_error
from app.db import get_db
from app.models import AdSettings, AppUser, Permission, RefreshToken, Role, RoleOuScope
from app.services.audit import audit

router = APIRouter(prefix="/admin", tags=["admin"])


# ------------------------------------------------------------------ users
class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    full_name: str = ""
    email: str | None = None
    auth_source: str = Field("local", pattern="^(local|ad)$")
    password: str | None = None
    is_active: bool = True
    role_ids: list[int] = []
    domain_ids: list[int] = []


class UserUpdate(BaseModel):
    full_name: str | None = None
    email: str | None = None
    is_active: bool | None = None
    role_ids: list[int] | None = None
    domain_ids: list[int] | None = None


def _user_out(u: AppUser) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "full_name": u.full_name,
        "email": u.email,
        "auth_source": u.auth_source,
        "is_active": u.is_active,
        "mfa_enabled": u.mfa_enabled,
        "must_change_password": u.must_change_password,
        "locked": bool(u.locked_until and u.locked_until > utcnow()),
        "last_login_at": u.last_login_at,
        "created_at": u.created_at,
        "roles": [{"id": r.id, "name": r.name} for r in u.roles],
        "domains": [{"id": d.id, "name": d.name} for d in u.domains],
    }


def _roles(db: Session, ids: list[int]) -> list[Role]:
    roles = list(db.scalars(select(Role).where(Role.id.in_(ids)))) if ids else []
    if len(roles) != len(set(ids)):
        raise HTTPException(400, "Unknown role id.")
    return roles


def _domains(db: Session, ids: list[int]) -> list[AdSettings]:
    rows = list(db.scalars(select(AdSettings).where(AdSettings.id.in_(ids)))) if ids else []
    if len(rows) != len(set(ids)):
        raise HTTPException(400, "Unknown domain id.")
    return rows


def _admin_count(db: Session, exclude_user_id: int | None = None) -> int:
    admin = db.scalar(select(Role).where(Role.name == ADMIN_ROLE, Role.is_system.is_(True)))
    if not admin:
        return 0
    return sum(1 for u in admin.users if u.is_active and u.id != exclude_user_id)


@router.get("/users")
def list_users(db: Session = Depends(get_db), _=Depends(require("rbac.user.manage"))):
    return [_user_out(u) for u in db.scalars(select(AppUser).order_by(AppUser.username))]


@router.post("/users")
def create_user(body: UserIn, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.user.manage"))):
    if db.scalar(select(AppUser).where(AppUser.username == body.username.strip())):
        raise HTTPException(409, "Username already exists.")
    temp_password = None
    password_hash = None
    if body.auth_source == "local":
        if body.password:
            err = password_policy_error(body.password)
            if err:
                raise HTTPException(400, err)
            password = body.password
        else:
            password = temp_password = generate_password()
        password_hash = hash_password(password)
    u = AppUser(
        username=body.username.strip(),
        full_name=body.full_name,
        email=body.email or None,
        auth_source=body.auth_source,
        password_hash=password_hash,
        is_active=body.is_active,
        must_change_password=body.auth_source == "local",
        roles=_roles(db, body.role_ids),
        domains=_domains(db, body.domain_ids),
    )
    db.add(u)
    db.commit()
    audit(actor, "app_user.create", "app_user", u.username, {"roles": [r.name for r in u.roles]}, ip=client_ip(request))
    return {**_user_out(u), "temporary_password": temp_password}


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.user.manage"))):
    u = db.get(AppUser, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    before = _user_out(u)
    if body.full_name is not None:
        u.full_name = body.full_name
    if body.email is not None:
        u.email = body.email or None
    if body.is_active is not None:
        if not body.is_active and u.id == actor.id:
            raise HTTPException(400, "You cannot deactivate yourself.")
        u.is_active = body.is_active
    if body.role_ids is not None:
        u.roles = _roles(db, body.role_ids)
    if body.domain_ids is not None:
        u.domains = _domains(db, body.domain_ids)
    db.flush()
    if _admin_count(db) == 0:
        db.rollback()
        raise HTTPException(400, "At least one active Admin must remain.")
    db.commit()
    audit(actor, "app_user.update", "app_user", u.username,
          {"before_roles": [r["name"] for r in before["roles"]], "after_roles": [r.name for r in u.roles],
           "is_active": u.is_active, "domains": [d.name for d in u.domains]}, ip=client_ip(request))
    return _user_out(u)


@router.delete("/users/{user_id}")
def delete_user(user_id: int, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.user.manage"))):
    u = db.get(AppUser, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    if u.id == actor.id:
        raise HTTPException(400, "You cannot delete yourself.")
    if _admin_count(db, exclude_user_id=u.id) == 0:
        raise HTTPException(400, "At least one active Admin must remain.")
    db.delete(u)
    db.commit()
    audit(actor, "app_user.delete", "app_user", u.username, ip=client_ip(request))
    return {"ok": True}


@router.post("/users/{user_id}/reset-password")
def reset_user_password(user_id: int, request: Request, db: Session = Depends(get_db),
                        actor: AppUser = Depends(require("rbac.user.manage"))):
    u = db.get(AppUser, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    if u.auth_source != "local":
        raise HTTPException(400, "This user signs in with Active Directory.")
    pw = generate_password()
    u.password_hash = hash_password(pw)
    u.must_change_password = True
    u.locked_until = None
    u.failed_logins = 0
    db.execute(update(RefreshToken).where(RefreshToken.user_id == u.id, RefreshToken.revoked_at.is_(None))
               .values(revoked_at=utcnow()))
    db.commit()
    audit(actor, "app_user.reset_password", "app_user", u.username, ip=client_ip(request))
    return {"temporary_password": pw}


@router.post("/users/{user_id}/unlock")
def unlock_user(user_id: int, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.user.manage"))):
    u = db.get(AppUser, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    u.locked_until = None
    u.failed_logins = 0
    db.commit()
    audit(actor, "app_user.unlock", "app_user", u.username, ip=client_ip(request))
    return _user_out(u)


@router.post("/users/{user_id}/reset-mfa")
def reset_user_mfa(user_id: int, request: Request, db: Session = Depends(get_db),
                   actor: AppUser = Depends(require("rbac.user.manage"))):
    u = db.get(AppUser, user_id)
    if not u:
        raise HTTPException(404, "User not found.")
    u.mfa_enabled = False
    u.mfa_secret_enc = None
    db.commit()
    audit(actor, "app_user.reset_mfa", "app_user", u.username, ip=client_ip(request))
    return _user_out(u)


# ------------------------------------------------------------------ roles
class RoleIn(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    description: str = ""
    permissions: list[str] = []
    ou_scopes: list[str] = []


def _role_out(r: Role) -> dict:
    return {
        "id": r.id,
        "name": r.name,
        "description": r.description,
        "is_system": r.is_system,
        "permissions": sorted(p.code for p in r.permissions),
        "ou_scopes": [s.ou_dn for s in r.ou_scopes],
        "user_count": len(r.users),
    }


def _perms(db: Session, codes: list[str]) -> list[Permission]:
    perms = list(db.scalars(select(Permission).where(Permission.code.in_(codes)))) if codes else []
    unknown = set(codes) - {p.code for p in perms}
    if unknown:
        raise HTTPException(400, f"Unknown permission(s): {', '.join(sorted(unknown))}")
    return perms


@router.get("/permissions")
def list_permissions(_=Depends(require("rbac.role.manage"))):
    return [{"code": c, "group": g, "description": d} for c, g, d in PERMISSIONS]


@router.get("/roles")
def list_roles(db: Session = Depends(get_db), _=Depends(require("rbac.role.manage"))):
    return [_role_out(r) for r in db.scalars(select(Role).order_by(Role.id))]


@router.get("/domains/options")
def domain_options(db: Session = Depends(get_db), _=Depends(require("rbac.user.manage"))):
    """Every domain, so an user manager can grant access to it (the /domains list only shows one's own)."""
    return [{"id": d.id, "name": d.name, "is_active": d.is_active}
            for d in db.scalars(select(AdSettings).order_by(AdSettings.name))]


@router.get("/roles/options")
def role_options(db: Session = Depends(get_db), _=Depends(require("rbac.user.manage"))):
    return [{"id": r.id, "name": r.name} for r in db.scalars(select(Role).order_by(Role.id))]


@router.post("/roles")
def create_role(body: RoleIn, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.role.manage"))):
    if db.scalar(select(Role).where(Role.name == body.name.strip())):
        raise HTTPException(409, "A role with that name exists.")
    r = Role(name=body.name.strip(), description=body.description, permissions=_perms(db, body.permissions),
             ou_scopes=[RoleOuScope(ou_dn=o.strip()) for o in body.ou_scopes if o.strip()])
    db.add(r)
    db.commit()
    audit(actor, "role.create", "role", r.name, _role_out(r), ip=client_ip(request))
    return _role_out(r)


@router.put("/roles/{role_id}")
def update_role(role_id: int, body: RoleIn, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.role.manage"))):
    r = db.get(Role, role_id)
    if not r:
        raise HTTPException(404, "Role not found.")
    before = _role_out(r)
    if r.is_system:
        # The Admin role always has every permission and no OU limit, so nobody can lock everyone out.
        r.description = body.description
    else:
        clash = db.scalar(select(Role).where(Role.name == body.name.strip(), Role.id != r.id))
        if clash:
            raise HTTPException(409, "A role with that name exists.")
        r.name = body.name.strip()
        r.description = body.description
        r.permissions = _perms(db, body.permissions)
        r.ou_scopes = [RoleOuScope(ou_dn=o.strip()) for o in body.ou_scopes if o.strip()]
    db.commit()
    audit(actor, "role.update", "role", r.name, {"before": before, "after": _role_out(r)}, ip=client_ip(request))
    return _role_out(r)


@router.delete("/roles/{role_id}")
def delete_role(role_id: int, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("rbac.role.manage"))):
    r = db.get(Role, role_id)
    if not r:
        raise HTTPException(404, "Role not found.")
    if r.is_system:
        raise HTTPException(400, "The Admin role cannot be deleted.")
    name = r.name
    db.delete(r)
    db.commit()
    audit(actor, "role.delete", "role", name, ip=client_ip(request))
    return {"ok": True}
