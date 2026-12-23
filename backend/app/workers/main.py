import asyncio
import logging

from arq.connections import RedisSettings

from app.core.config import settings
from app.services.imports import execute_job, validate_job

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def validate(ctx, job_id: int) -> None:
    await asyncio.to_thread(validate_job, job_id)


async def execute(ctx, job_id: int) -> None:
    await asyncio.to_thread(execute_job, job_id)


class WorkerSettings:
    functions = [validate, execute]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 4
    job_timeout = 3 * 3600
    max_tries = 1
