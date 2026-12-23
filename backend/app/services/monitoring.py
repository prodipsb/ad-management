"""Monitoring: findings computed from the synchronised directory, sync health, the request pipeline and the
application's own security events. Each finding states what was checked, so numbers are never unexplained."""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.deps import user_permissions
from app.models import AdSettings, AppUser, AuditLog, DirectoryUser, PasswordResetLog, ProvisionRequest, SyncRun
from app.services import reports, workflow

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
PENDING_AGE_DAYS = 7


def _f(id_, sev, title, count, detail, report=None, params=None):
    return {"id": id_, "severity": sev, "title": title, "count": count, "detail": detail,
            "report": report, "report_params": params or {}}


def overview(db: Session, s: AdSettings, user: AppUser, stale_days: int = 90, now: datetime | None = None) -> dict:
    now = now or utcnow()
    perms = user_permissions(user)
    findings: list[dict] = []

    # ---- sync health: every directory figure below is only as fresh as this
    last = db.scalar(select(SyncRun).where(SyncRun.domain_id == s.id).order_by(SyncRun.id.desc()).limit(1))
    ok_at = reports.last_sync(db, s.id)
    max_age = timedelta(minutes=max(s.sync_interval_minutes * 3, 60)) if s.sync_enabled else timedelta(hours=24)
    if ok_at is None:
        findings.append(_f("sync_never", "high", "Directory has never been synchronised", 0,
                           "The directory figures are empty until a sync has run.", "sync_history"))
    else:
        if last and last.status == "failed":
            findings.append(_f("sync_failed", "high", "Last directory sync failed", 1, (last.error or "")[:300],
                               "sync_history"))
        if now - ok_at > max_age:
            findings.append(_f("sync_stale", "medium", "Directory data is out of date", 1,
                               f"Last successful sync {ok_at:%Y-%m-%d %H:%M} UTC; expected within "
                               f"{int(max_age.total_seconds() // 3600)} h.", "sync_history"))

    # ---- security alerts raised from Windows events (only meaningful for people who may see alerts)
    if "alert.view" in perms:
        from app.services import alerts as alert_svc

        oc = alert_svc.open_counts(db, s.id)
        n_alerts = sum(oc.values())
        if n_alerts:
            findings.append(_f("alerts_open", "high" if oc.get("high") else "medium", "Open security alerts", n_alerts,
                               ", ".join(f"{v} {k}" for k, v in sorted(oc.items())) + ". Review them under Alerts."))

    base = select(func.count()).select_from(DirectoryUser).where(DirectoryUser.domain_id == s.id,
                                                                   DirectoryUser.deleted_at.is_(None))
    base = reports.scope_filter(base, user)
    users = db.scalar(base)
    enabled = db.scalar(base.where(DirectoryUser.enabled.is_(True)))
    locked = db.scalar(base.where(DirectoryUser.locked.is_(True)))
    created_30d = db.scalar(base.where(DirectoryUser.when_created >= now - timedelta(days=30)))
    stale = db.scalar(base.where(DirectoryUser.enabled.is_(True), DirectoryUser.last_logon.is_not(None),
                                 DirectoryUser.last_logon < now - timedelta(days=stale_days)))
    never = db.scalar(base.where(DirectoryUser.enabled.is_(True), DirectoryUser.last_logon.is_(None),
                                 DirectoryUser.when_created < now - timedelta(days=30)))

    priv = [u for u in db.scalars(reports.scope_filter(select(DirectoryUser).where(
        DirectoryUser.domain_id == s.id, DirectoryUser.deleted_at.is_(None), DirectoryUser.enabled.is_(True)), user))
        if reports.privileged_groups_of(u)]
    if ok_at:
        if priv:
            findings.append(_f("privileged", "medium", "Enabled privileged accounts", len(priv),
                               "Members of Domain Admins, Enterprise Admins and similar groups. Review that each "
                               "is still needed.", "privileged_accounts"))
        if stale:
            findings.append(_f("stale", "medium", f"Enabled accounts without sign-in for {stale_days}+ days", stale,
                               "Candidates for disabling.", "stale_accounts", {"days": stale_days}))
        if locked:
            findings.append(_f("locked", "low", "Locked accounts", locked, "Currently locked out in AD.", "users",
                               {"state": "locked"}))
        if never:
            findings.append(_f("never", "low", "Accounts that never signed in", never,
                               "Enabled, created more than 30 days ago, no sign-in recorded.", "never_logged_on"))

    # ---- provisioning pipeline
    if "request.view" in perms:
        rs = select(func.count()).select_from(ProvisionRequest).where(ProvisionRequest.domain_id == s.id)
        failed = db.scalar(rs.where(ProvisionRequest.status == workflow.FAILED))
        old = db.scalar(rs.where(ProvisionRequest.status.in_(workflow.OPEN_STATES - {workflow.PROVISIONING, workflow.FAILED}),
                                 ProvisionRequest.updated_at < now - timedelta(days=PENDING_AGE_DAYS)))
        if failed:
            findings.append(_f("req_failed", "high", "Provisioning requests that failed", failed,
                               "Need an IT Admin to retry or investigate.", "provisioning", {"status": "failed"}))
        if old:
            findings.append(_f("req_old", "medium", f"Requests waiting more than {PENDING_AGE_DAYS} days", old,
                               "No step has been taken on them.", "provisioning"))

    # ---- security events (application-wide: the audit log has no domain)
    app_events = None
    if "audit.view" in perms:
        since = now - timedelta(hours=24)
        bad_logins = db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "auth.login", AuditLog.result == "failure", AuditLog.created_at >= since))
        app_locked = db.scalar(select(func.count()).select_from(AppUser).where(AppUser.locked_until > now))
        reset_fail = db.scalar(select(func.count()).select_from(PasswordResetLog).where(
            PasswordResetLog.domain_id == s.id, PasswordResetLog.created_at >= since,
            (PasswordResetLog.reset_result == "failed") | (PasswordResetLog.delivery_result == "failed")))
        app_events = {"failed_logins_24h": bad_logins, "app_accounts_locked": app_locked, "failed_resets_24h": reset_fail}
        if bad_logins >= 10:
            findings.append(_f("bad_logins", "medium", "Many failed sign-ins to this application (24 h)", bad_logins,
                               "Across all domains; see the audit log for sources.", None))
        if app_locked:
            findings.append(_f("app_locked", "low", "Application accounts currently locked", app_locked,
                               "Too many failed sign-ins.", None))
        if reset_fail:
            findings.append(_f("reset_failed", "medium", "Password resets that failed or were not delivered (24 h)",
                               reset_fail, "The employee may be waiting for a working password.", "password_resets"))

    findings.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], -f["count"]))
    trend = [{"at": r.finished_at, "users": r.users_seen} for r in db.scalars(
        select(SyncRun).where(SyncRun.domain_id == s.id, SyncRun.status == "success")
        .order_by(SyncRun.id.desc()).limit(30))][::-1]
    return {
        "domain": {"id": s.id, "name": s.name},
        "data_as_of": ok_at,
        "metrics": {"users": users, "enabled": enabled, "disabled": users - enabled, "locked": locked,
                    "created_30d": created_30d, "privileged": len(priv), "stale": stale, "stale_days": stale_days},
        "findings": findings,
        "security": app_events,
        "trend": trend,
    }
