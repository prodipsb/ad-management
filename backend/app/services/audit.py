import logging

from app.db import SessionLocal
from app.models import AppUser, AuditLog

log = logging.getLogger("audit")

_SECRET_KEYS = {"password", "new_password", "current_password", "bind_password", "otp"}


def _scrub(details: dict | None) -> dict:
    return {k: ("***" if k in _SECRET_KEYS else v) for k, v in (details or {}).items()}


def audit(
    actor: AppUser | None,
    action: str,
    target_type: str = "",
    target: str = "",
    details: dict | None = None,
    result: str = "success",
    message: str | None = None,
    ip: str = "",
    actor_username: str | None = None,
    domain_id: int | None = None,
) -> None:
    """Writes in its own session so an audit entry survives a rollback of the caller's work."""
    from app.core.domains import current_domain

    if domain_id is None:
        domain_id = current_domain.get()
    db = SessionLocal()
    try:
        db.add(
            AuditLog(
                domain_id=domain_id,
                actor_id=actor.id if actor else None,
                actor_username=actor_username or (actor.username if actor else ""),
                actor_ip=ip,
                action=action,
                target_type=target_type,
                target=(target or "")[:512],
                details=_scrub(details),
                result=result,
                message=message,
            )
        )
        db.commit()
    except Exception:  # never let auditing break the request, but make it visible
        log.exception("Failed to write audit log for %s", action)
    finally:
        db.close()
