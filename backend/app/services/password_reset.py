"""Scoped password reset. The temporary password exists only in this function's locals and the e-mail."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import settings
from app.core.deps import user_ou_scopes, user_permissions
from app.core.security import generate_password
from app.models import PasswordResetLog
from app.services import mailer, supervision
from app.services.ad.base import Directory, DirectoryError, dn_in_scope
from app.services.audit import audit
from app.services.workflow import WorkflowError


def _rate_check(db: Session, domain_id: int, actor_id: int, sam: str) -> None:
    since = utcnow() - timedelta(hours=1)
    by_actor = db.scalar(select(func.count()).select_from(PasswordResetLog).where(
        PasswordResetLog.requester_id == actor_id, PasswordResetLog.created_at >= since))
    if by_actor >= settings.reset_rate_per_hour:
        raise WorkflowError("Too many password resets in the last hour. Try again later.", 429)
    by_target = db.scalar(select(func.count()).select_from(PasswordResetLog).where(
        PasswordResetLog.domain_id == domain_id,
        func.lower(PasswordResetLog.target_sam) == sam.lower(), PasswordResetLog.created_at >= since))
    if by_target >= settings.reset_rate_per_target_hour:
        raise WorkflowError("This account was reset too often in the last hour.", 429)


def reset(db: Session, d: Directory, actor, domain_id: int, target_sam: str, scope: str, ip: str = "") -> PasswordResetLog:
    perms = user_permissions(actor)
    if scope == "supervisor":
        if "password.reset.assigned" not in perms:
            raise WorkflowError("Not allowed.", 403)
        if not supervision.is_assigned(db, domain_id, actor.id, target_sam):
            # Same answer whether or not the account exists: no enumeration through this endpoint.
            raise WorkflowError("This employee is not assigned to you.", 403)
    elif scope == "monitoring":
        if "password.reset.monitoring" not in perms:
            raise WorkflowError("Not allowed.", 403)
    else:
        raise WorkflowError("Unknown scope.", 422)

    if not actor.email:
        raise WorkflowError("Your account has no e-mail address; the temporary password cannot be delivered.", 422)
    if not mailer.enabled():
        raise WorkflowError("E-mail delivery is not configured, so passwords cannot be reset.", 503)
    _rate_check(db, domain_id, actor.id, target_sam)

    try:
        user = d.find_by_sam(target_sam)
    except DirectoryError as e:
        raise WorkflowError(f"Active Directory: {e}", 502)
    if not user:
        raise WorkflowError("Account not found.", 404)
    if scope == "monitoring":
        scopes = user_ou_scopes(actor)
        if not scopes:  # None (unrestricted) is not acceptable for monitoring: it must be explicitly scoped
            raise WorkflowError("Your role has no OU scope; monitoring resets need an explicit scope.", 403)
        if not dn_in_scope(user.dn, scopes):
            raise WorkflowError("This account is outside your scope.", 403)

    log = PasswordResetLog(domain_id=domain_id, requester_id=actor.id, requester_name=actor.username, scope=scope,
                           target_sam=user.sam, target_guid=user.guid, delivered_to=actor.email)
    db.add(log)
    db.flush()
    password = generate_password(16)
    try:
        d.reset_password(user.guid, password, True)
        log.reset_result = "success"
    except DirectoryError as e:
        log.reset_result, log.delivery_result, log.error = "failed", "skipped", str(e)[:500]
        db.commit()
        audit(actor, "password.reset", "user", user.sam, {"scope": scope}, "failure", str(e), ip=ip)
        raise WorkflowError(f"Password reset failed: {e}", 502)
    try:
        mailer.send(
            actor.email,
            f"Temporary password for {user.sam}",
            f"Username: {user.sam}\nTemporary password: {password}\n\n"
            "The employee must change this password at next sign-in. Share it only through an approved channel "
            "and delete this message afterwards.\n",
        )
        log.delivery_result = "sent"
    except mailer.MailError as e:
        log.delivery_result, log.error = "failed", str(e)
    finally:
        password = ""  # noqa: F841 - drop our reference as soon as possible
    db.commit()
    ok = log.delivery_result == "sent"
    audit(actor, "password.reset", "user", user.sam, {"scope": scope, "delivery": log.delivery_result},
          "success" if ok else "failure", log.error, ip=ip)
    return log
