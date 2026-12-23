import hmac
import logging
from contextlib import asynccontextmanager

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import ad, admin, alerts, auth, domains, imports, misc, reports, requests, supervisors, sync, worker_api
from app.core.config import settings
from app.core.redis import get_redis
from app.db import engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.arq = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    yield
    await app.state.arq.aclose()


app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_EXEMPT = {"/api/v1/auth/login"}
# The Windows worker authenticates with a bearer token (no cookies), so there is no ambient credential to forge.
CSRF_EXEMPT_PREFIXES = ("/api/v1/worker/",)


@app.middleware("http")
async def csrf_protect(request: Request, call_next):
    """Double-submit cookie: state-changing API calls must echo the csrf_token cookie in X-CSRF-Token."""
    path = request.url.path
    if request.method not in SAFE_METHODS and path.startswith("/api/") and path not in CSRF_EXEMPT \
            and not path.startswith(CSRF_EXEMPT_PREFIXES):
        cookie = request.cookies.get("csrf_token", "")
        header = request.headers.get("x-csrf-token", "")
        if not cookie or not header or not hmac.compare_digest(cookie, header):
            return JSONResponse({"detail": "CSRF token missing or invalid. Reload the page."}, status_code=403)
    response = await call_next(request)
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


for r in (auth.router, admin.router, ad.router, imports.router, misc.router, requests.router,
          requests.validation_router, supervisors.router, supervisors.reset_router, domains.router, sync.router, reports.router, reports.monitoring_router,
          worker_api.router, worker_api.admin_router, alerts.router):
    app.include_router(r, prefix="/api/v1")


@app.get("/api/health")
def health():
    checks = {}
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as e:
        checks["database"] = f"error: {e.__class__.__name__}"
    try:
        get_redis().ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"error: {e.__class__.__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "degraded", **checks}, status_code=200 if ok else 503)
