from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.permissions import ADMIN_ROLE, ALL_CODES
from app.core.security import decode_access_token
from app.db import get_db
from app.models import AppUser


def client_ip(request: Request) -> str:
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


def user_permissions(user: AppUser) -> set[str]:
    perms: set[str] = set()
    for role in user.roles:
        if role.is_system and role.name == ADMIN_ROLE:
            return set(ALL_CODES)
        perms.update(p.code for p in role.permissions)
    return perms


def user_ou_scopes(user: AppUser) -> list[str] | None:
    """None = unrestricted. A role without OU scopes is unrestricted; scopes from all roles are combined."""
    scopes: list[str] = []
    for role in user.roles:
        if not role.ou_scopes:
            return None
        scopes.extend(s.ou_dn for s in role.ou_scopes)
    return scopes if user.roles else []


def get_current_user(request: Request, db: Session = Depends(get_db)) -> AppUser:
    token = request.cookies.get("access_token")
    payload = decode_access_token(token) if token else None
    if not payload:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    user = db.get(AppUser, int(payload["sub"]))
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return user


def get_active_user(user: AppUser = Depends(get_current_user)) -> AppUser:
    if user.must_change_password:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "password_change_required")
    return user


def require(*codes: str):
    def dep(user: AppUser = Depends(get_active_user)) -> AppUser:
        have = user_permissions(user)
        missing = [c for c in codes if c not in have]
        if missing:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing permission: {', '.join(missing)}")
        return user

    return dep


def require_any(*codes: str):
    def dep(user: AppUser = Depends(get_active_user)) -> AppUser:
        if not user_permissions(user) & set(codes):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires one of: {', '.join(codes)}")
        return user

    return dep
