"""Job queue between the backend and the Windows PowerShell workers.

Rules this module enforces:
- a job is claimed by exactly one worker (atomic UPDATE ... WHERE status='queued', checked by rowcount);
- a claim is only a LEASE: the worker must acknowledge receipt before it runs anything. A claim whose response was
  lost (worker crashed, connection dropped) is never acknowledged and goes back to the queue, so a job is either
  not started, or started by exactly one worker that is known to have received it;
- only the acknowledging worker may report a result, and only once;
- passwords never enter the job row: they sit in the secret store until the worker acknowledges, then are dropped.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models import AdJob, AdWorker
from app.services import secret_store

# The only operations a worker is ever asked to run.
OPS = {"create_user", "set_enabled", "unlock", "reset_password", "add_to_group", "remove_from_group",
       "create_group", "update_group", "delete_group"}
SECRET_OPS = {"create_user", "reset_password"}

SECRET_TTL = 600          # a password waits at most this long for a worker
HEARTBEAT_FRESH = timedelta(minutes=10)
ACK_WINDOW = timedelta(seconds=15)   # a claim not acknowledged within this is handed out again
TOKEN_PREFIX = "adw_"


def new_token() -> tuple[str, str, str]:
    """(token to show once, sha256 to store, short hint). 256 bits of entropy, so a plain hash is enough."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return token, hash_token(token), token[-4:]


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate(db: Session, token: str) -> AdWorker | None:
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    w = db.scalar(select(AdWorker).where(AdWorker.token_hash == hash_token(token)))
    if w and hmac.compare_digest(w.token_hash, hash_token(token)) and w.is_active:
        return w
    return None


def worker_online(db: Session, domain_id: int, now: datetime | None = None) -> bool:
    cutoff = (now or utcnow()) - HEARTBEAT_FRESH
    return db.scalar(select(AdWorker.id).where(
        AdWorker.domain_id == domain_id, AdWorker.is_active.is_(True), AdWorker.last_seen_at >= cutoff
    ).limit(1)) is not None


def enqueue(db: Session, domain_id: int, op: str, payload: dict, secret: str | None = None) -> int:
    if op not in OPS:
        raise ValueError(f"unknown operation {op!r}")
    if (op in SECRET_OPS) != (secret is not None):
        raise ValueError(f"operation {op!r} {'needs' if op in SECRET_OPS else 'must not carry'} a secret")
    if "password" in payload:
        raise ValueError("a password must never be placed in a job payload")
    job = AdJob(domain_id=domain_id, op=op, payload=payload, has_secret=secret is not None, status="queued")
    db.add(job)
    db.commit()
    if secret is not None:
        secret_store.put(f"job:{job.id}", secret, SECRET_TTL)
    return job.id


def requeue_unacked(db: Session, domain_id: int) -> int:
    res = db.execute(update(AdJob).where(
        AdJob.domain_id == domain_id, AdJob.status == "claimed",
        AdJob.claimed_at < utcnow() - ACK_WINDOW).values(status="queued", claimed_by=None, claimed_at=None))
    db.commit()
    return res.rowcount


def claim(db: Session, worker: AdWorker) -> tuple[AdJob, str | None] | None:
    """Oldest queued job of the worker's domain, or None. Safe to call from many workers at once.
    The password is peeked, not consumed: it is dropped when the worker acknowledges."""
    requeue_unacked(db, worker.domain_id)
    candidates = db.scalars(select(AdJob.id).where(
        AdJob.domain_id == worker.domain_id, AdJob.status == "queued").order_by(AdJob.id).limit(5)).all()
    for job_id in candidates:
        res = db.execute(update(AdJob).where(AdJob.id == job_id, AdJob.status == "queued").values(
            status="claimed", claimed_by=worker.id, claimed_at=utcnow()))
        db.commit()
        if res.rowcount == 1:
            job = db.get(AdJob, job_id)
            pw = secret_store.peek(f"job:{job_id}") if job.has_secret else None
            return job, pw
    return None


def ack(db: Session, worker: AdWorker, job_id: int) -> bool:
    """The worker confirms it received the job and is about to run it. False: not (or no longer) its job."""
    res = db.execute(update(AdJob).where(
        AdJob.id == job_id, AdJob.claimed_by == worker.id, AdJob.status == "claimed",
        AdJob.claimed_at >= utcnow() - ACK_WINDOW * 4).values(status="running"))
    db.commit()
    if res.rowcount == 1:
        secret_store.discard(f"job:{job_id}")
        return True
    return False


def complete(db: Session, worker: AdWorker, job_id: int, ok: bool, result: dict | None, error: str | None) -> bool:
    """True if recorded; False if the job is not running under this worker (unknown, foreign or already finished)."""
    res = db.execute(update(AdJob).where(
        AdJob.id == job_id, AdJob.claimed_by == worker.id, AdJob.status == "running",
    ).values(status="done" if ok else "failed", result=result if ok else None,
             error=None if ok else (error or "worker reported failure")[:2000], finished_at=utcnow()))
    db.commit()
    return res.rowcount == 1


def expire_if_unclaimed(db: Session, job_id: int) -> bool:
    """Called by the waiting backend on timeout. Queued or merely leased (never acknowledged) jobs never ran, so they
    can be dropped safely. False means a worker acknowledged it and is running it: the outcome is unknown."""
    res = db.execute(update(AdJob).where(AdJob.id == job_id, AdJob.status.in_(("queued", "claimed"))).values(
        status="expired", error="no worker picked this job up in time", finished_at=utcnow()))
    db.commit()
    if res.rowcount == 1:
        secret_store.pop(f"job:{job_id}")  # nobody will use it: drop the password
        return True
    return False


def purge_old(db: Session, days: int = 90) -> int:
    from sqlalchemy import delete
    res = db.execute(delete(AdJob).where(AdJob.created_at < utcnow() - timedelta(days=days),
                                         AdJob.status.in_(("done", "failed", "expired"))))
    db.commit()
    return res.rowcount
