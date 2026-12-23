import asyncio
import logging

from arq import cron
from arq.connections import RedisSettings

from app.core.config import settings
from app.db import SessionLocal
from app.services import alerts, sync
from app.services.imports import execute_job, validate_job

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def validate(ctx, job_id: int) -> None:
    await asyncio.to_thread(validate_job, job_id)


async def execute(ctx, job_id: int) -> None:
    await asyncio.to_thread(execute_job, job_id)


async def sync_domain(ctx, run_id: int) -> None:
    await asyncio.to_thread(sync.execute_run, run_id)


async def sync_tick(ctx) -> None:
    """Every minute: start scheduled syncs that are due, then run them (one at a time per worker slot)."""
    for run_id in await asyncio.to_thread(sync.tick):
        await asyncio.to_thread(sync.execute_run, run_id)


def _alert_tick() -> None:
    with SessionLocal() as db:
        alerts.tick(db)


async def alert_tick(ctx) -> None:
    """Every minute: collector health, e-mail for new alerts, and (hourly) retention."""
    await asyncio.to_thread(_alert_tick)


class WorkerSettings:
    functions = [validate, execute, sync_domain]
    cron_jobs = [cron(sync_tick, second=0, timeout=3 * 3600), cron(alert_tick, second=30, timeout=300)]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 4
    job_timeout = 3 * 3600
    max_tries = 1
