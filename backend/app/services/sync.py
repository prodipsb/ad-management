"""Directory synchronisation: read AD into a local snapshot and record what changed.

Read-only towards AD. The snapshot is only touched after AD answered completely, a run never half-applies
(single transaction), and a sync that would "remove" most of the directory is refused unless forced: that
pattern means a wrong base DN or a partial answer, not that everybody left.
"""

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import AdSettings, DirectoryGroup, DirectoryUser, SyncRun
from app.services.ad import open_directory
from app.services.ad.base import AdUser, Directory, DirectoryError
from app.services.workflow import WorkflowError

log = logging.getLogger(__name__)

MAX_CHANGES = 500  # entries stored per run; the counters stay exact
STALE_AFTER = timedelta(hours=2)  # a "running" run older than this is dead (worker crashed)
GUARD_MIN_KNOWN = 10
GUARD_FRACTION = 0.5
TRACKED = ("sam", "display_name", "dn", "upn", "mail", "enabled", "locked", "department", "title", "company",
           "employee_id")


class SyncGuard(Exception):
    pass


def _cn(dn: str) -> str:
    first = dn.split(",", 1)[0]
    return first[3:] if first.lower().startswith("cn=") else first


def start_run(db: Session, domain_id: int, trigger: str, started_by: str = "", force: bool = False) -> SyncRun:
    """Creates the run row; refuses if one is already active for the domain (row lock closes the race)."""
    db.scalar(select(AdSettings.id).where(AdSettings.id == domain_id).with_for_update())
    now = datetime.utcnow()
    for r in db.scalars(select(SyncRun).where(SyncRun.domain_id == domain_id,
                                              SyncRun.status.in_(("queued", "running")))):
        if now - r.started_at > STALE_AFTER:
            r.status, r.finished_at, r.error = "failed", now, "Timed out (worker stopped?)."
        else:
            db.rollback()
            raise WorkflowError("A sync is already running for this domain.", 409)
    run = SyncRun(domain_id=domain_id, trigger=trigger, started_by=started_by, force=force, status="queued",
                  started_at=now)
    db.add(run)
    db.commit()
    return run


def due(db: Session, s: AdSettings, now: datetime | None = None) -> bool:
    now = now or datetime.utcnow()
    last = db.scalar(select(SyncRun.started_at).where(SyncRun.domain_id == s.id)
                     .order_by(SyncRun.started_at.desc()).limit(1))
    return last is None or now - last >= timedelta(minutes=s.sync_interval_minutes)


def next_due(db: Session, s: AdSettings) -> datetime | None:
    if not s.sync_enabled or not s.is_active:
        return None
    last = db.scalar(select(SyncRun.started_at).where(SyncRun.domain_id == s.id)
                     .order_by(SyncRun.started_at.desc()).limit(1))
    return (last + timedelta(minutes=s.sync_interval_minutes)) if last else datetime.utcnow()


def _apply(db: Session, d: Directory, run: SyncRun) -> None:
    now = datetime.utcnow()
    users = [u for u in d.all_users() if u.guid]
    groups = d.all_groups()  # both fetched before anything is written

    existing = {u.guid: u for u in db.scalars(select(DirectoryUser).where(DirectoryUser.domain_id == run.domain_id))}
    known_active = [u for u in existing.values() if u.deleted_at is None]
    seen = {u.guid for u in users}
    would_remove = [u for u in known_active if u.guid not in seen]
    if not run.force and len(known_active) >= GUARD_MIN_KNOWN and (
            not users or len(would_remove) > len(known_active) * GUARD_FRACTION):
        raise SyncGuard(f"Refusing to apply: AD returned {len(users)} users but {len(known_active)} are known "
                        f"({len(would_remove)} would be marked removed). Check the base DN and service account; "
                        "run again with 'force' if this is intended.")

    changes: list[dict] = []

    def note(entry: dict) -> None:
        run.changes_total += 1
        if len(changes) < MAX_CHANGES:
            changes.append(entry)

    for u in users:
        row = existing.get(u.guid)
        if row is None:
            db.add(_new_row(run.domain_id, u, now))
            run.users_added += 1
            note({"type": "added", "sam": u.sam, "name": u.display_name})
            continue
        diff = {f: [getattr(row, f), getattr(u, f)] for f in TRACKED if getattr(row, f) != getattr(u, f)}
        old_g, new_g = set(row.groups or []), set(u.groups)
        if old_g != new_g:
            diff["groups_added"] = sorted(_cn(g) for g in new_g - old_g)
            diff["groups_removed"] = sorted(_cn(g) for g in old_g - new_g)
        restored = row.deleted_at is not None
        if diff or restored:
            run.users_changed += 1
            note({"type": "restored" if restored else "changed", "sam": u.sam, "name": u.display_name, "fields": diff})
        _copy(row, u)
        row.last_seen_at, row.deleted_at = now, None

    for row in would_remove:
        row.deleted_at = now
        run.users_removed += 1
        note({"type": "removed", "sam": row.sam, "name": row.display_name})

    gexisting = {g.dn: g for g in db.scalars(select(DirectoryGroup).where(DirectoryGroup.domain_id == run.domain_id))}
    gseen = set()
    for g in groups:
        gseen.add(g["dn"])
        row = gexisting.get(g["dn"])
        if row is None:
            db.add(DirectoryGroup(domain_id=run.domain_id, dn=g["dn"], name=g["name"], last_seen_at=now))
            run.groups_added += 1
            note({"type": "group_added", "name": g["name"]})
        else:
            row.name, row.last_seen_at = g["name"], now
            row.deleted_at = None
    for dn, row in gexisting.items():
        if dn not in gseen and row.deleted_at is None:
            row.deleted_at = now
            run.groups_removed += 1
            note({"type": "group_removed", "name": row.name})

    run.users_seen, run.groups_seen, run.changes = len(users), len(groups), changes


def _copy(row: DirectoryUser, u: AdUser) -> None:
    for f in TRACKED:
        setattr(row, f, getattr(u, f))
    row.groups, row.when_created, row.last_logon = list(u.groups), u.when_created, u.last_logon


def _new_row(domain_id: int, u: AdUser, now: datetime) -> DirectoryUser:
    row = DirectoryUser(domain_id=domain_id, guid=u.guid, first_seen_at=now, last_seen_at=now)
    _copy(row, u)
    return row


def run_sync(db: Session, d: Directory, run: SyncRun) -> SyncRun:
    """Executes a prepared run against a directory. Never raises: the outcome is on the run row."""
    run.status = "running"
    run.users_seen = run.users_added = run.users_changed = run.users_removed = 0
    run.groups_seen = run.groups_added = run.groups_removed = run.changes_total = 0
    db.commit()
    try:
        _apply(db, d, run)
        run.status = "success"
    except SyncGuard as e:
        db.rollback()
        run.status, run.error = "failed", str(e)
    except DirectoryError as e:
        db.rollback()
        run.status, run.error = "failed", f"Active Directory: {e}"[:2000]
    except Exception as e:  # noqa: BLE001 - the history must say it failed, whatever the cause
        db.rollback()
        log.exception("sync run %s crashed", run.id)
        run.status, run.error = "failed", f"Unexpected error: {type(e).__name__}"
    if run.status == "failed":  # the rollback discarded the counters with the half-built changes
        run.users_added = run.users_changed = run.users_removed = run.groups_added = run.groups_removed = 0
        run.changes, run.changes_total = [], 0
    run.finished_at = datetime.utcnow()
    db.commit()
    return run


def execute_run(run_id: int) -> None:
    """Worker entry point: own session, own directory connection."""
    db = SessionLocal()
    try:
        run = db.get(SyncRun, run_id)
        if not run or run.status not in ("queued",):
            return
        s = db.get(AdSettings, run.domain_id)
        if not s or not s.is_active:
            run.status, run.error, run.finished_at = "failed", "Domain is disabled or gone.", datetime.utcnow()
            db.commit()
            return
        try:
            d = open_directory(s)
        except DirectoryError as e:
            run.status, run.error, run.finished_at = "failed", f"Active Directory: {e}"[:2000], datetime.utcnow()
            db.commit()
            return
        try:
            run_sync(db, d, run)
        finally:
            d.close()
    finally:
        db.close()


def tick() -> list[int]:
    """Scheduler: start a run for every enabled domain whose interval has elapsed. Returns the run ids."""
    db = SessionLocal()
    started: list[int] = []
    try:
        for s in db.scalars(select(AdSettings).where(AdSettings.is_active.is_(True),
                                                     AdSettings.sync_enabled.is_(True))):
            if not due(db, s):
                continue
            try:
                started.append(start_run(db, s.id, "scheduled").id)
            except WorkflowError:
                continue  # one is already running
    finally:
        db.close()
    return started
