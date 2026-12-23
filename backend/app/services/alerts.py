"""Windows security events -> alerts.

Events arrive from the worker (an allow-listed set of ids only), are stored once, and are evaluated against a small
set of rules. A rule firing creates (or refreshes) one alert per fingerprint; a person acknowledges or resolves it.
New high/medium alerts are e-mailed to the domain's recipients by the minute tick, so a mail outage never loses an
alert, it only delays the mail.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import AdSettings, AdWorker, Alert, SecurityEvent
from app.services import mailer
from app.services.ad.base import PRIVILEGED_GROUPS
from app.services.worker_queue import worker_online

log = logging.getLogger(__name__)

# What the worker may report. Logon successes (4624) are deliberately absent: far too much volume for what they show.
EVENT_LABELS = {
    4625: "Failed logon", 4740: "Account locked out", 4720: "Account created", 4722: "Account enabled",
    4725: "Account disabled", 4726: "Account deleted", 4738: "Account changed", 4767: "Account unlocked",
    4723: "Password change attempt", 4724: "Password reset", 4728: "Added to global group", 4729: "Removed from global group",
    4732: "Added to local group", 4733: "Removed from local group", 4756: "Added to universal group",
    4757: "Removed from universal group",
}
EVENT_IDS = frozenset(EVENT_LABELS)
GROUP_ADD = {4728, 4732, 4756}

RULES: dict[str, dict] = {
    "lockout_repeat": {"title": "Repeated account lockouts", "severity": "medium", "threshold": 3, "window_minutes": 60},
    "failed_logon_burst": {"title": "Many failed logons for one account", "severity": "medium", "threshold": 10, "window_minutes": 10},
    "password_spray": {"title": "One source failing against many accounts", "severity": "high", "threshold": 8, "window_minutes": 10},
    "privileged_group_add": {"title": "Member added to a privileged group", "severity": "high"},
    "account_deleted": {"title": "Account deleted", "severity": "medium"},
    "account_created_unexpected": {"title": "Account created by an unexpected actor", "severity": "high"},
    "bulk_password_reset": {"title": "Many password resets by one actor", "severity": "medium", "threshold": 10, "window_minutes": 10},
}
SYSTEM_RULES = {"collector_stalled": "Event collector is not reporting", "collector_error": "Event collector reports an error"}

NOTIFY_SEVERITIES = {"high", "medium"}
MAX_NOTIFY_ATTEMPTS = 5
NOTIFY_MAX_AGE = timedelta(hours=24)  # never mail a backlog from days ago when recipients are added later
COLLECTOR_STALL = timedelta(minutes=15)
EVENT_RETENTION = timedelta(days=90)
RESOLVED_RETENTION = timedelta(days=365)


def rule_config(s: AdSettings, rule: str) -> dict:
    cfg = dict(RULES[rule])
    cfg["enabled"] = True
    over = (s.alert_config or {}).get(rule) or {}
    for k in ("enabled", "threshold", "window_minutes"):
        if k in over and (k != "threshold" or "threshold" in cfg) and (k != "window_minutes" or "window_minutes" in cfg):
            cfg[k] = over[k]
    return cfg


def validate_config(raw: dict) -> dict:
    """Returns a cleaned {rule: {...}} or raises ValueError. Unknown rules/keys are rejected, not ignored."""
    out: dict[str, dict] = {}
    for rule, over in (raw or {}).items():
        if rule not in RULES:
            raise ValueError(f"Unknown rule '{rule}'.")
        if not isinstance(over, dict):
            raise ValueError(f"Rule '{rule}': expected an object.")
        clean: dict = {}
        for k, v in over.items():
            if k == "enabled" and isinstance(v, bool):
                clean[k] = v
            elif k == "threshold" and "threshold" in RULES[rule] and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 1000:
                clean[k] = v
            elif k == "window_minutes" and "window_minutes" in RULES[rule] and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 1440:
                clean[k] = v
            else:
                raise ValueError(f"Rule '{rule}': invalid setting '{k}'.")
        out[rule] = clean
    return out


def split_list(text: str) -> list[str]:
    return [x.strip() for x in (text or "").replace(";", ",").replace("\n", ",").split(",") if x.strip()]


# ------------------------------------------------------------------------------------------------ ingestion
def cursor(db: Session, domain_id: int, source_host: str) -> int | None:
    return db.scalar(select(func.max(SecurityEvent.record_id)).where(
        SecurityEvent.domain_id == domain_id, SecurityEvent.source_host == source_host))


def _clip(v, n: int) -> str:
    return "".join(ch for ch in str(v or "") if ch >= " " and ch != "\x7f")[:n]


def ingest(db: Session, s: AdSettings, source_host: str, raw_events: list[dict], now: datetime | None = None) -> dict:
    """Stores new events (idempotent on host + record id) and evaluates the rules on them."""
    now = now or datetime.utcnow()
    source_host = _clip(source_host, 128).lower()
    known = set(db.scalars(select(SecurityEvent.record_id).where(
        SecurityEvent.domain_id == s.id, SecurityEvent.source_host == source_host,
        SecurityEvent.record_id.in_([int(e["record_id"]) for e in raw_events if str(e.get("record_id", "")).isdigit()] or [-1]))))
    fresh: list[SecurityEvent] = []
    dup = rejected = 0
    for e in raw_events:
        try:
            rid, eid = int(e["record_id"]), int(e["event_id"])
            when = datetime.fromisoformat(str(e["time"]).replace("Z", "+00:00"))
            if when.tzinfo:
                when = when.astimezone(timezone.utc).replace(tzinfo=None)
        except (KeyError, ValueError, TypeError):
            rejected += 1
            continue
        if eid not in EVENT_IDS or rid < 0 or when > now + timedelta(days=1):
            rejected += 1
            continue
        if rid in known:
            dup += 1
            continue
        known.add(rid)
        fresh.append(SecurityEvent(
            domain_id=s.id, source_host=source_host, record_id=rid, event_id=eid, occurred_at=when,
            actor=_clip(e.get("actor"), 128), target=_clip(e.get("target"), 128), group_name=_clip(e.get("group"), 256),
            member_dn=_clip(e.get("member_dn"), 512), source_ip=_clip(e.get("source_ip"), 64),
            workstation=_clip(e.get("workstation"), 128), detail=_clip(e.get("detail"), 256)))
    db.add_all(fresh)
    db.commit()
    raised = evaluate(db, s, fresh, now)
    return {"accepted": len(fresh), "duplicates": dup, "rejected": rejected, "alerts": raised}


# ------------------------------------------------------------------------------------------------ rules
def raise_alert(db: Session, s: AdSettings, rule: str, severity: str, title: str, detail: str, subject: str,
                fingerprint: str, now: datetime) -> bool:
    """True when a NEW alert was opened (a repeat of an open/acknowledged one only refreshes it)."""
    fp = f"{s.id}:{fingerprint}"[:300]
    a = db.scalar(select(Alert).where(Alert.fingerprint == fp, Alert.status.in_(("open", "acknowledged"))))
    if a:
        a.last_seen_at, a.occurrences, a.detail = now, a.occurrences + 1, detail
        db.commit()
        return False
    db.add(Alert(domain_id=s.id, rule=rule, severity=severity, title=title[:256], detail=detail, subject=subject[:256],
                 fingerprint=fp, first_seen_at=now, last_seen_at=now))
    db.commit()
    return True


def evaluate(db: Session, s: AdSettings, events: list[SecurityEvent], now: datetime) -> int:
    if not events:
        return 0
    n = 0
    cfg = {r: rule_config(s, r) for r in RULES}
    expected = {a.lower() for a in split_list(s.alert_expected_actors)}
    priv = {g.lower() for g in PRIVILEGED_GROUPS}

    def fire(rule, detail, subject, fp):
        nonlocal n
        c = cfg[rule]
        if raise_alert(db, s, rule, c["severity"], c["title"], detail, subject, fp, now):
            n += 1

    by_target: dict[tuple[int, str], datetime] = {}
    by_source: dict[str, datetime] = {}
    by_actor: dict[str, datetime] = {}
    for e in events:
        if e.event_id in (4740, 4625) and e.target:
            k = (e.event_id, e.target.lower())
            by_target[k] = max(by_target.get(k, e.occurred_at), e.occurred_at)
        if e.event_id == 4625 and (e.source_ip or e.workstation):
            k2 = (e.source_ip or e.workstation).lower()
            by_source[k2] = max(by_source.get(k2, e.occurred_at), e.occurred_at)
        if e.event_id == 4724 and e.actor:
            by_actor[e.actor.lower()] = max(by_actor.get(e.actor.lower(), e.occurred_at), e.occurred_at)

        if e.event_id in GROUP_ADD and cfg["privileged_group_add"]["enabled"] and e.group_name.lower() in priv:
            fire("privileged_group_add",
                 f"{e.member_dn or e.target or 'a member'} was added to {e.group_name} by {e.actor or 'unknown'} "
                 f"at {e.occurred_at:%Y-%m-%d %H:%M} UTC (DC {e.source_host}).", e.group_name, f"priv:{e.source_host}:{e.record_id}")
        if e.event_id == 4726 and cfg["account_deleted"]["enabled"]:
            fire("account_deleted", f"{e.target} was deleted by {e.actor or 'unknown'} at {e.occurred_at:%Y-%m-%d %H:%M} UTC.",
                 e.target, f"del:{e.source_host}:{e.record_id}")
        if e.event_id == 4720 and expected and e.actor.lower() not in expected and cfg["account_created_unexpected"]["enabled"]:
            fire("account_created_unexpected",
                 f"{e.target} was created by {e.actor or 'unknown'}, who is not in the expected creators list "
                 f"({', '.join(sorted(expected))}).", e.target, f"new:{e.source_host}:{e.record_id}")

    c = cfg["lockout_repeat"]
    for (eid, target), at in by_target.items():
        if eid == 4740 and c["enabled"]:
            cnt = db.scalar(select(func.count()).select_from(SecurityEvent).where(
                SecurityEvent.domain_id == s.id, SecurityEvent.event_id == 4740, func.lower(SecurityEvent.target) == target,
                SecurityEvent.occurred_at > at - timedelta(minutes=c["window_minutes"]), SecurityEvent.occurred_at <= at)) or 0
            if cnt >= c["threshold"]:
                fire("lockout_repeat", f"{target} was locked out {cnt} times within {c['window_minutes']} minutes.",
                     target, f"lockout:{target}")
        if eid == 4625 and cfg["failed_logon_burst"]["enabled"]:
            cb = cfg["failed_logon_burst"]
            cnt = db.scalar(select(func.count()).select_from(SecurityEvent).where(
                SecurityEvent.domain_id == s.id, SecurityEvent.event_id == 4625, func.lower(SecurityEvent.target) == target,
                SecurityEvent.occurred_at > at - timedelta(minutes=cb["window_minutes"]), SecurityEvent.occurred_at <= at)) or 0
            if cnt >= cb["threshold"]:
                fire("failed_logon_burst", f"{cnt} failed logons for {target} within {cb['window_minutes']} minutes.",
                     target, f"fail:{target}")

    c = cfg["password_spray"]
    if c["enabled"]:
        for src, at in by_source.items():
            rows = db.execute(select(func.lower(SecurityEvent.target)).where(
                SecurityEvent.domain_id == s.id, SecurityEvent.event_id == 4625,
                func.lower(func.coalesce(func.nullif(SecurityEvent.source_ip, ""), SecurityEvent.workstation)) == src,
                SecurityEvent.occurred_at > at - timedelta(minutes=c["window_minutes"]),
                SecurityEvent.occurred_at <= at).distinct()).all()
            if len(rows) >= c["threshold"]:
                fire("password_spray", f"{src} failed to sign in to {len(rows)} different accounts within "
                                       f"{c['window_minutes']} minutes.", src, f"spray:{src}")

    c = cfg["bulk_password_reset"]
    if c["enabled"]:
        for actor, at in by_actor.items():
            cnt = db.scalar(select(func.count()).select_from(SecurityEvent).where(
                SecurityEvent.domain_id == s.id, SecurityEvent.event_id == 4724, func.lower(SecurityEvent.actor) == actor,
                SecurityEvent.occurred_at > at - timedelta(minutes=c["window_minutes"]), SecurityEvent.occurred_at <= at)) or 0
            if cnt >= c["threshold"]:
                fire("bulk_password_reset", f"{actor} reset {cnt} passwords within {c['window_minutes']} minutes.",
                     actor, f"bulkpw:{actor}")
    return n


# ------------------------------------------------------------------------------------------------ collector health
def check_collectors(db: Session, now: datetime | None = None) -> int:
    now = now or datetime.utcnow()
    n = 0
    for s in db.scalars(select(AdSettings).where(AdSettings.is_active.is_(True))):
        workers = db.scalars(select(AdWorker).where(AdWorker.domain_id == s.id, AdWorker.is_active.is_(True))).all()
        for w in workers:
            stalled_fp, err_fp = f"collector_stalled:{w.id}", f"collector_error:{w.id}"
            online = w.last_seen_at and now - w.last_seen_at < timedelta(minutes=10)
            stalled = bool(s.event_collection and online and (not w.events_polled_at or now - w.events_polled_at > COLLECTOR_STALL))
            errored = bool(s.event_collection and w.events_error)
            if stalled and raise_alert(db, s, "collector_stalled", "medium", SYSTEM_RULES["collector_stalled"],
                                       f"Worker {w.name} is online but has not reported its event collector for over "
                                       f"{int(COLLECTOR_STALL.total_seconds() // 60)} minutes.", w.name, stalled_fp, now):
                n += 1
            if errored and raise_alert(db, s, "collector_error", "medium", SYSTEM_RULES["collector_error"],
                                       f"Worker {w.name}: {w.events_error}", w.name, err_fp, now):
                n += 1
            for fp, bad in ((stalled_fp, stalled), (err_fp, errored)):
                if not bad:
                    _auto_resolve(db, f"{s.id}:{fp}", now)
    return n


def _auto_resolve(db: Session, fingerprint: str, now: datetime) -> None:
    for a in db.scalars(select(Alert).where(Alert.fingerprint == fingerprint, Alert.status.in_(("open", "acknowledged")))):
        a.status, a.handled_by, a.handled_at, a.note = "resolved", "system", now, "Condition cleared."
    db.commit()


# ------------------------------------------------------------------------------------------------ notification
def _body(s: AdSettings, a: Alert) -> str:
    return (f"{a.severity.upper()} alert on domain '{s.name}'\n\n{a.title}\n{a.detail}\n\n"
            f"First seen: {a.first_seen_at:%Y-%m-%d %H:%M} UTC\nRule: {a.rule}\n\n"
            "Review it under Alerts in the AD Control Center.\n")


def send_pending(db: Session, now: datetime | None = None) -> int:
    now = now or datetime.utcnow()
    if not mailer.enabled():
        return 0
    sent = 0
    pending = db.scalars(select(Alert).where(
        Alert.notified_at.is_(None), Alert.notify_attempts < MAX_NOTIFY_ATTEMPTS, Alert.status == "open",
        Alert.severity.in_(NOTIFY_SEVERITIES), Alert.first_seen_at > now - NOTIFY_MAX_AGE).order_by(Alert.id)).all()
    for a in pending:
        s = db.get(AdSettings, a.domain_id)
        rcpts = split_list(s.alert_emails) if s else []
        if not rcpts:
            continue
        ok = True
        for r in rcpts:
            try:
                mailer.send(r, f"[AD alert · {a.severity}] {a.title}", _body(s, a))
            except mailer.MailError as e:
                ok = False
                log.warning("alert %s mail failed: %s", a.id, type(e).__name__)
        if ok:
            a.notified_at = now
            sent += 1
        else:
            a.notify_attempts += 1
        db.commit()
    return sent


def purge(db: Session, now: datetime | None = None) -> None:
    now = now or datetime.utcnow()
    db.execute(delete(SecurityEvent).where(SecurityEvent.occurred_at < now - EVENT_RETENTION))
    db.execute(delete(Alert).where(Alert.status == "resolved", Alert.handled_at < now - RESOLVED_RETENTION))
    db.commit()


def tick(db: Session, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    out = {"collector_alerts": check_collectors(db, now), "mails": send_pending(db, now)}
    if now.minute == 0:
        purge(db, now)
    return out


def open_counts(db: Session, domain_id: int) -> dict:
    rows = db.execute(select(Alert.severity, func.count()).where(
        Alert.domain_id == domain_id, Alert.status == "open").group_by(Alert.severity)).all()
    return {sev: cnt for sev, cnt in rows}
