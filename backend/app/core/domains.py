"""Which AD domains a caller may touch. Enforced on the server for every domain-bound endpoint."""

from contextvars import ContextVar

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import user_permissions
from app.models import AdSettings, AppUser, user_domains


# The domain the current request/job is acting on. audit() records it, so entries can be filtered per domain.
# Set by domain_for in synchronous handlers; async handlers and background jobs pass domain_id to audit() explicitly.
current_domain: ContextVar[int | None] = ContextVar("current_domain", default=None)


def sees_all_domains(user: AppUser) -> bool:
    return "domain.manage" in user_permissions(user)


def accessible_domains(db: Session, user: AppUser, include_inactive: bool = False) -> list[AdSettings]:
    stmt = select(AdSettings).order_by(AdSettings.is_default.desc(), AdSettings.name)
    if not sees_all_domains(user):
        stmt = stmt.where(AdSettings.id.in_(select(user_domains.c.domain_id).where(user_domains.c.user_id == user.id)))
    if not include_inactive:
        stmt = stmt.where(AdSettings.is_active.is_(True))
    return list(db.scalars(stmt))


def domain_for(db: Session, user: AppUser, domain_id: int | None, *, allow_inactive: bool = False) -> AdSettings:
    """The domain the caller asked for (or their first/default one), after checking they may use it."""
    if domain_id is None:
        allowed = accessible_domains(db, user, include_inactive=allow_inactive)
        if not allowed:
            raise HTTPException(403, "You have not been given access to any domain.")
        current_domain.set(allowed[0].id)
        return allowed[0]  # default domain first, if they can use it
    s = db.get(AdSettings, domain_id)
    # Same answer for "does not exist" and "not yours": domains are not enumerable by id.
    if not s or (not sees_all_domains(user) and not _member(db, user, s.id)):
        raise HTTPException(404, "Domain not found.")
    if not s.is_active and not allow_inactive:
        raise HTTPException(409, "This domain is disabled.")
    current_domain.set(s.id)
    return s


def _member(db: Session, user: AppUser, domain_id: int) -> bool:
    return db.scalar(select(user_domains.c.user_id).where(
        user_domains.c.user_id == user.id, user_domains.c.domain_id == domain_id)) is not None


def can_use_domain(db: Session, user: AppUser, domain_id: int) -> bool:
    return sees_all_domains(user) or _member(db, user, domain_id)
