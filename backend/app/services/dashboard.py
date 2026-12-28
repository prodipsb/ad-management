"""Numbers behind the home page. Each section is included only when the caller may see that data."""

from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.deps import user_permissions
from app.models import AdSettings, AppUser, AuditLog, DirectoryUser, ProvisionRequest
from app.services import alerts, reports

TOP_DEPARTMENTS = 5
ATTENTION = [  # (request status, permission that can act on it, text, button)
    ("failed", "request.provision", "failed provisioning requests", "Retry"),
    ("pending_soc", "request.soc_edit", "requests waiting for SOC review", "Review"),
    ("pending_confirmation", "request.confirm", "requests waiting for confirmation", "Confirm"),
    ("pending_approval", "request.approve", "requests waiting for approval", "Approve"),
    ("approved", "request.provision", "approved requests ready to provision", "Provision"),
]


def _kind(action: str, result: str) -> list[str]:
    """Which dashboard series an audit entry counts towards."""
    if action.endswith(".mail"):  # delivery status of a reset that is already counted
        return []
    if not (action.startswith(("ad.user.", "ad.group.")) or action in ("password.reset", "request.provision")):
        return []
    if result != "success":
        return ["failed"]
    kinds = ["changes"]
    if action in ("ad.user.create", "request.provision"):
        kinds.append("created")
    if action in ("ad.user.reset_password", "password.reset"):
        kinds.append("resets")
    return kinds


def activity(db: Session, domain_id: int, days: int, now: datetime) -> dict:
    """Counts per UTC hour (the browser turns them into local days and hours) plus the previous period's totals."""
    since = now - timedelta(days=days)
    rows = db.execute(select(AuditLog.created_at, AuditLog.action, AuditLog.result).where(
        AuditLog.domain_id == domain_id, AuditLog.created_at >= since - timedelta(days=days),
        or_(AuditLog.action.like("ad.%"), AuditLog.action.in_(("password.reset", "request.provision")))))
    hours: dict[datetime, dict[str, int]] = {}
    totals = {"created": 0, "resets": 0, "failed": 0, "changes": 0}
    previous = dict(totals)
    for at, action, result in rows:
        for kind in _kind(action, result):
            if at < since:
                previous[kind] += 1
                continue
            totals[kind] += 1
            hour = at.replace(minute=0, second=0, microsecond=0)
            bucket = hours.setdefault(hour, {"created": 0, "resets": 0, "failed": 0, "changes": 0})
            bucket[kind] += 1
    return {"totals": totals, "previous": previous,
            "hours": [{"at": h.isoformat() + "Z", **v} for h, v in sorted(hours.items())]}


def directory(db: Session, s: AdSettings, user: AppUser, days: int, now: datetime) -> dict:
    """From the synchronised copy of AD, limited to the caller's OU scope."""
    base = reports.scope_filter(select(func.count()).select_from(DirectoryUser).where(
        DirectoryUser.domain_id == s.id, DirectoryUser.deleted_at.is_(None)), user)
    total = db.scalar(base)
    disabled = db.scalar(base.where(DirectoryUser.enabled.is_(False)))
    locked = db.scalar(base.where(DirectoryUser.enabled.is_(True), DirectoryUser.locked.is_(True)))
    rows = db.execute(reports.scope_filter(
        select(DirectoryUser.department, func.count()).where(
            DirectoryUser.domain_id == s.id, DirectoryUser.deleted_at.is_(None)), user
    ).group_by(DirectoryUser.department)).all()
    named = sorted(((d, n) for d, n in rows if d), key=lambda r: (-r[1], r[0].lower()))
    departments = [{"name": d, "count": n} for d, n in named[:TOP_DEPARTMENTS]]
    other = sum(n for _, n in named[TOP_DEPARTMENTS:])
    unset = sum(n for d, n in rows if not d)
    departments += [{"name": name, "count": n} for name, n in (("Other", other), ("Not set", unset)) if n]
    return {
        "synced_at": reports.last_sync(db, s.id),
        "total": total, "enabled": total - disabled - locked, "disabled": disabled, "locked": locked,
        "new_in_ad": db.scalar(base.where(DirectoryUser.when_created >= now - timedelta(days=days))),
        "departments": departments,
    }


def attention(db: Session, s: AdSettings, user: AppUser, locked: int) -> list[dict]:
    perms = user_permissions(user)
    out: list[dict] = []
    if "request.view" in perms:
        counts = dict(db.execute(select(ProvisionRequest.status, func.count()).where(
            ProvisionRequest.domain_id == s.id).group_by(ProvisionRequest.status)).all())
        for status, perm, text, button in ATTENTION:
            if perm in perms and counts.get(status):
                out.append({"key": status, "count": counts[status], "text": text, "button": button,
                            "href": f"/requests?status={status}", "tone": "high" if status == "failed" else "medium"})
    if locked:
        out.append({"key": "locked", "count": locked, "text": "locked accounts", "button": "View",
                    "href": "/monitoring" if "monitoring.view" in perms else "/ad-users", "tone": "high"})
    return out


def build(db: Session, s: AdSettings, user: AppUser, days: int, now: datetime | None = None) -> dict:
    now = now or utcnow()
    perms = user_permissions(user)
    directory_data = directory(db, s, user, days, now) if "ad.user.view" in perms else None
    act = activity(db, s.id, days, now)
    return {
        "days": days,
        "activity": act,
        "directory": directory_data,
        "attention": attention(db, s, user, directory_data["locked"] if directory_data else 0),
        "alerts": alerts.open_counts(db, s.id) if "alert.view" in perms else None,
    }
