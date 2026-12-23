"""Monitoring overview and report catalogue / export."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.deps import client_ip, require, user_permissions
from app.core.domains import domain_for
from app.db import get_db
from app.models import AppUser
from app.services import monitoring, reports
from app.services.audit import audit

monitoring_router = APIRouter(prefix="/monitoring", tags=["monitoring"])
router = APIRouter(prefix="/reports", tags=["reports"])

PREVIEW_ROWS = 200


@monitoring_router.get("/overview")
def overview(domain_id: int | None = None, stale_days: int = Query(90, ge=7, le=3650), db: Session = Depends(get_db),
             user: AppUser = Depends(require("monitoring.view"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    return monitoring.overview(db, s, user, stale_days)


@router.get("")
def catalogue(user: AppUser = Depends(require("report.view"))):
    perms = user_permissions(user)
    return [{"key": r.key, "title": r.title, "description": r.description, "params": r.params,
             "from_snapshot": r.from_snapshot}
            for r in reports.REPORTS.values() if r.perm in perms]


@router.get("/{key}")
def run_report(key: str, request: Request, domain_id: int | None = None,
               format: str = Query("json", pattern="^(json|csv|xlsx|pdf)$"), db: Session = Depends(get_db),
               user: AppUser = Depends(require("report.view"))):
    rep = reports.REPORTS.get(key)
    perms = user_permissions(user)
    if not rep or rep.perm not in perms:  # same answer for "no such report" and "not yours"
        raise HTTPException(404, "Report not found.")
    if format != "json" and "report.export" not in perms:
        raise HTTPException(403, "Missing permission: report.export")
    s = domain_for(db, user, domain_id, allow_inactive=True)
    declared = {p["name"] for p in rep.params}
    params = {k: v for k, v in request.query_params.items() if k in declared}
    try:
        result = reports.run(db, s, user, key, params)
        if format != "json":
            content, name, media = reports.export(result, format, s.name, params)
    except reports.ReportError as e:
        raise HTTPException(e.status, e.message)
    if format == "json":
        total = len(result["rows"])
        return {**result, "rows": result["rows"][:PREVIEW_ROWS], "total": total, "preview_only": total > PREVIEW_ROWS,
                "params": params}
    audit(user, "report.export", "report", key, {"domain": s.name, "format": format, "rows": len(result["rows"]),
                                                "params": params}, ip=client_ip(request))
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"',
                                                        "Cache-Control": "no-store"})
