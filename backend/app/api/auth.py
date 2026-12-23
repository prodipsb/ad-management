import base64
import io
import secrets
from datetime import datetime, timedelta

import pyotp
import qrcode
import qrcode.image.svg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import client_ip, get_current_user, user_ou_scopes, user_permissions
from app.core.redis import get_redis
from app.core.security import (
    create_access_token,
    decrypt,
    dummy_verify,
    encrypt,
    hash_password,
    new_refresh_token,
    password_policy_error,
    token_hash,
    verify_password,
)
from app.db import get_db
from app.models import AppUser, RefreshToken
from app.services.ad import directory_for
from app.services.ad.base import DirectoryError
from app.services.audit import audit

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_PATH = "/api/v1/auth"


class LoginIn(BaseModel):
    username: str
    password: str
    otp: str | None = None


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str


class OtpIn(BaseModel):
    otp: str


class DisableMfaIn(BaseModel):
    password: str
    otp: str


def me_payload(user: AppUser) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "email": user.email,
        "auth_source": user.auth_source,
        "roles": [r.name for r in user.roles],
        "permissions": sorted(user_permissions(user)),
        "ou_scopes": user_ou_scopes(user),
        "must_change_password": user.must_change_password,
        "mfa_enabled": user.mfa_enabled,
    }


def _set_cookies(resp: Response, access: str, refresh: str) -> None:
    common = {"httponly": True, "secure": settings.cookie_secure, "samesite": "strict"}
    resp.set_cookie("access_token", access, max_age=settings.access_token_minutes * 60, path="/", **common)
    resp.set_cookie("refresh_token", refresh, max_age=settings.refresh_token_days * 86400, path=REFRESH_PATH, **common)
    resp.set_cookie(
        "csrf_token",
        secrets.token_urlsafe(32),
        max_age=settings.refresh_token_days * 86400,
        path="/",
        httponly=False,
        secure=settings.cookie_secure,
        samesite="strict",
    )


def _clear_cookies(resp: Response) -> None:
    resp.delete_cookie("access_token", path="/")
    resp.delete_cookie("refresh_token", path=REFRESH_PATH)
    resp.delete_cookie("csrf_token", path="/")


def _issue(db: Session, user: AppUser, request: Request, resp: Response) -> None:
    refresh = new_refresh_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=token_hash(refresh),
            expires_at=datetime.utcnow() + timedelta(days=settings.refresh_token_days),
            user_agent=(request.headers.get("user-agent") or "")[:255],
            ip=client_ip(request),
        )
    )
    db.commit()
    _set_cookies(resp, create_access_token(user.id), refresh)


def _rate_limit(ip: str) -> None:
    r = get_redis()
    key = f"login-rate:{ip}"
    n = r.incr(key)
    if n == 1:
        r.expire(key, 60)
    if n > settings.login_rate_per_minute:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many login attempts. Try again in a minute.")


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip = client_ip(request)
    _rate_limit(ip)
    bad = HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password.")

    user = db.scalar(select(AppUser).where(AppUser.username == body.username.strip()))
    if not user:
        dummy_verify()
        audit(None, "auth.login", "app_user", body.username[:64], result="failure", message="unknown user", ip=ip,
              actor_username=body.username[:64])
        raise bad
    if not user.is_active:
        dummy_verify()
        raise bad
    if user.locked_until and user.locked_until > datetime.utcnow():
        raise HTTPException(status.HTTP_423_LOCKED, "Account is locked. Try again later or ask an admin.")

    if user.auth_source == "ad":
        try:
            with directory_for(db) as d:
                ok = d.authenticate(user.username, body.password)
        except DirectoryError:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Active Directory is unreachable.")
    else:
        ok = verify_password(body.password, user.password_hash)

    if not ok:
        user.failed_logins += 1
        if user.failed_logins >= settings.max_login_attempts:
            user.locked_until = datetime.utcnow() + timedelta(minutes=settings.lockout_minutes)
            user.failed_logins = 0
        db.commit()
        audit(user, "auth.login", "app_user", user.username, result="failure", message="bad password", ip=ip)
        raise bad

    if user.mfa_enabled:
        if not body.otp:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "mfa_required")
        if not pyotp.TOTP(decrypt(user.mfa_secret_enc)).verify(body.otp.strip(), valid_window=1):
            user.failed_logins += 1
            db.commit()
            audit(user, "auth.login", "app_user", user.username, result="failure", message="bad MFA code", ip=ip)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid MFA code.")

    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = datetime.utcnow()
    db.commit()
    _issue(db, user, request, response)
    audit(user, "auth.login", "app_user", user.username, ip=ip)
    return me_payload(user)


@router.post("/refresh")
def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get("refresh_token")
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No session")
    rt = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash(token)))
    if not rt:
        _clear_cookies(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid session")
    if rt.revoked_at:
        # A rotated token was used again: possible theft. End every session of this user.
        db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == rt.user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.utcnow())
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session revoked")
    if rt.expires_at < datetime.utcnow():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired")
    user = db.get(AppUser, rt.user_id)
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid session")
    rt.revoked_at = datetime.utcnow()
    db.commit()
    _issue(db, user, request, response)
    return me_payload(user)


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get("refresh_token")
    if token:
        rt = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash(token)))
        if rt and not rt.revoked_at:
            rt.revoked_at = datetime.utcnow()
            db.commit()
    _clear_cookies(response)
    return {"ok": True}


@router.get("/me")
def me(user: AppUser = Depends(get_current_user)):
    return me_payload(user)


@router.post("/change-password")
def change_password(
    body: ChangePasswordIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)
):
    if user.auth_source != "local":
        raise HTTPException(400, "This account signs in with Active Directory; change the password in Windows.")
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is wrong.")
    if body.new_password == body.current_password:
        raise HTTPException(400, "New password must be different.")
    err = password_policy_error(body.new_password)
    if err:
        raise HTTPException(400, err)
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    db.commit()
    audit(user, "auth.change_password", "app_user", user.username, ip=client_ip(request))
    return me_payload(user)


@router.post("/mfa/setup")
def mfa_setup(user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.mfa_enabled:
        raise HTTPException(400, "MFA is already enabled.")
    secret = pyotp.random_base32()
    user.mfa_secret_enc = encrypt(secret)
    db.commit()
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.username, issuer_name=settings.app_name)
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return {
        "secret": secret,
        "otpauth_uri": uri,
        "qr_svg_data_url": "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode(),
    }


@router.post("/mfa/enable")
def mfa_enable(body: OtpIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    secret = decrypt(user.mfa_secret_enc)
    if not secret or not pyotp.TOTP(secret).verify(body.otp.strip(), valid_window=1):
        raise HTTPException(400, "Invalid code. Check the time on your phone and try again.")
    user.mfa_enabled = True
    db.commit()
    audit(user, "auth.mfa_enable", "app_user", user.username, ip=client_ip(request))
    return me_payload(user)


@router.post("/mfa/disable")
def mfa_disable(
    body: DisableMfaIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)
):
    if not user.mfa_enabled:
        raise HTTPException(400, "MFA is not enabled.")
    if user.auth_source == "local" and not verify_password(body.password, user.password_hash):
        raise HTTPException(400, "Password is wrong.")
    if not pyotp.TOTP(decrypt(user.mfa_secret_enc)).verify(body.otp.strip(), valid_window=1):
        raise HTTPException(400, "Invalid code.")
    user.mfa_enabled = False
    user.mfa_secret_enc = None
    db.commit()
    audit(user, "auth.mfa_disable", "app_user", user.username, ip=client_ip(request))
    return me_payload(user)
