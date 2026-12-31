import hashlib

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.deps import client_ip, require_any, user_permissions
from app.core.domains import accessible_domains, can_use_domain, domain_for
from app.db import get_db
from app.models import AppUser, ImportJob, ImportRow
from app.services import imports as svc
from app.services.audit import audit
from app.services.provision_flow import writes_allowed

router = APIRouter(prefix="/imports", tags=["imports"])

EDITABLE = ["FirstName", "LastName", "DisplayName", *[c for c in svc.CREATE_COLUMNS if c != "Password"]]


def _job_out(j: ImportJob) -> dict:
    return {
        "id": j.id,
        "domain_id": j.domain_id,
        "mode": j.mode,
        "file_name": j.file_name,
        "status": j.status,
        "uploaded_by": j.uploaded_by_name,
        "total": j.total,
        "processed": j.processed,
        "ok_count": j.ok_count,
        "warn_count": j.warn_count,
        "error_count": j.error_count,
        "created_count": j.created_count,
        "failed_count": j.failed_count,
        "has_passwords": j.has_passwords,
        "message": j.message,
        "created_at": j.created_at,
        "started_at": j.started_at,
        "finished_at": j.finished_at,
    }


def _row_out(r: ImportRow) -> dict:
    raw = {k: v for k, v in r.raw.items() if k != svc.PASSWORD_KEY}
    raw["Password"] = "(set)" if r.raw.get(svc.PASSWORD_KEY) else ""
    return {
        "id": r.id,
        "row_no": r.row_no,
        "raw": raw,
        "result": r.result,
        "state": r.state,
        "messages": r.messages,
        "excluded": r.excluded,
        "create_status": r.create_status,
        "create_message": r.create_message,
        "ad_dn": r.ad_dn,
    }


def _get_job(db: Session, job_id: int, user: AppUser) -> ImportJob:
    j = db.get(ImportJob, job_id)
    if not j or not can_use_domain(db, user, j.domain_id):
        raise HTTPException(404, "Import not found.")
    if j.uploaded_by != user.id and "ad.import.view_all" not in user_permissions(user):
        raise HTTPException(404, "Import not found.")
    return j


DIRECT_CREATE_OFF = ("You cannot create accounts directly, because that skips review and approval. "
                     "Upload the file under Requests instead.")


def _may_create_directly(user: AppUser) -> bool:
    return svc.may_create_directly(user)


def _require_mode_permission(user: AppUser, mode: str) -> None:
    if mode == "create" and not _may_create_directly(user):
        raise HTTPException(409, DIRECT_CREATE_OFF)
    needed = "ad.import.create" if mode == "create" else "ad.import.check"
    if needed not in user_permissions(user):
        raise HTTPException(403, f"Missing permission: {needed}")


@router.get("/template")
def download_template(mode: str = Query("check", pattern="^(check|create|request)$"),
                      format: str = Query("csv", pattern="^(csv|xlsx)$"),
                      _=Depends(require_any("ad.import.check", "ad.import.create", "request.create"))):
    content, name, media = svc.template_file(mode, format)
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("")
async def upload(request: Request, file: UploadFile = File(...), mode: str = Form("check"),
                 domain_id: int | None = Query(None), db: Session = Depends(get_db),
                 user: AppUser = Depends(require_any("ad.import.check", "ad.import.create"))):
    if mode not in ("check", "create"):
        raise HTTPException(400, "mode must be check or create")
    _require_mode_permission(user, mode)
    dom = domain_for(db, user, domain_id)
    content = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    try:
        rows = await run_in_threadpool(svc.parse_upload, content, file.filename or "upload")
    except svc.ImportFileError as e:
        raise HTTPException(400, str(e))

    def save() -> ImportJob:
        job = ImportJob(domain_id=dom.id, mode=mode, uploaded_by=user.id, uploaded_by_name=user.username,
                        file_name=(file.filename or "upload")[:255], file_hash=hashlib.sha256(content).hexdigest(),
                        status="queued", total=len(rows))
        db.add(job)
        db.flush()
        db.add_all([ImportRow(job_id=job.id, row_no=i, raw=raw) for i, raw in enumerate(rows, start=1)])
        db.commit()
        return job

    job = await run_in_threadpool(save)
    await request.app.state.arq.enqueue_job("validate", job.id)
    audit(user, "ad.import.upload", "import_job", str(job.id), {"file": job.file_name, "rows": job.total, "mode": mode},
          ip=client_ip(request), domain_id=job.domain_id)
    return _job_out(job)


@router.get("")
def list_jobs(limit: int = Query(50, le=200), domain_id: int | None = None, db: Session = Depends(get_db),
              user: AppUser = Depends(require_any("ad.import.check", "ad.import.create", "ad.import.view_all"))):
    if domain_id is not None:
        domain_for(db, user, domain_id, allow_inactive=True)
        ids = [domain_id]
    else:
        ids = [d.id for d in accessible_domains(db, user, include_inactive=True)]
    q = select(ImportJob).where(ImportJob.domain_id.in_(ids)).order_by(ImportJob.id.desc()).limit(limit)
    if "ad.import.view_all" not in user_permissions(user):
        q = q.where(ImportJob.uploaded_by == user.id)
    return [_job_out(j) for j in db.scalars(q)]


@router.get("/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db),
            user: AppUser = Depends(require_any("ad.import.check", "ad.import.create", "ad.import.view_all"))):
    j = _get_job(db, job_id, user)
    eligible = db.scalar(select(func.count()).select_from(ImportRow).where(
        ImportRow.job_id == j.id, ImportRow.excluded.is_(False), ImportRow.state.in_(["ok", "warn"])))
    return {**_job_out(j), "eligible": eligible}


@router.get("/{job_id}/rows")
def get_rows(job_id: int, state: str | None = None, page: int = Query(1, ge=1), size: int = Query(100, le=1000),
             db: Session = Depends(get_db),
             user: AppUser = Depends(require_any("ad.import.check", "ad.import.create", "ad.import.view_all"))):
    j = _get_job(db, job_id, user)
    q = select(ImportRow).where(ImportRow.job_id == j.id)
    if state:
        q = q.where(ImportRow.state == state)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(ImportRow.row_no).offset((page - 1) * size).limit(size)).all()
    return {"total": total, "page": page, "size": size, "rows": [_row_out(r) for r in rows]}


class RowPatch(BaseModel):
    excluded: bool | None = None
    raw: dict[str, str] | None = None


def _editable(j: ImportJob) -> None:
    if j.status in ("queued", "validating", "executing"):
        raise HTTPException(409, "The job is running; wait until it finishes.")
    if j.status == "done" and j.mode == "create":
        raise HTTPException(409, "This import has already been executed.")


@router.patch("/{job_id}/rows/{row_id}")
def patch_row(job_id: int, row_id: int, body: RowPatch, db: Session = Depends(get_db),
              user: AppUser = Depends(require_any("ad.import.check", "ad.import.create"))):
    j = _get_job(db, job_id, user)
    _require_mode_permission(user, j.mode)
    _editable(j)
    r = db.get(ImportRow, row_id)
    if not r or r.job_id != j.id:
        raise HTTPException(404, "Row not found.")
    if body.excluded is not None:
        r.excluded = body.excluded
    if body.raw:
        raw = dict(r.raw)
        for k, v in body.raw.items():
            if k in EDITABLE:
                raw[k] = str(v).strip()
        r.raw = raw
    r.state = "pending"
    r.messages = ["Changed, run the check again."]
    j.status = "validated" if j.status != "failed" else j.status
    db.commit()
    return _row_out(r)


@router.post("/{job_id}/revalidate")
async def revalidate(job_id: int, request: Request, db: Session = Depends(get_db),
                     user: AppUser = Depends(require_any("ad.import.check", "ad.import.create"))):
    j = await run_in_threadpool(_get_job, db, job_id, user)
    _require_mode_permission(user, j.mode)
    _editable(j)
    j.status = "queued"
    await run_in_threadpool(db.commit)
    await request.app.state.arq.enqueue_job("validate", j.id)
    return _job_out(j)


@router.post("/{job_id}/execute")
async def execute(job_id: int, request: Request, db: Session = Depends(get_db),
                  user: AppUser = Depends(require_any("ad.import.create"))):
    if not _may_create_directly(user):
        raise HTTPException(409, DIRECT_CREATE_OFF)
    j = await run_in_threadpool(_get_job, db, job_id, user)
    if j.mode != "create":
        raise HTTPException(400, "This is a check-only import. Upload it again in Check + Preview mode to create users.")
    if j.status != "validated":
        raise HTTPException(409, f"Job must be validated first (status is {j.status}).")
    s = await run_in_threadpool(domain_for, db, user, j.domain_id)  # refuses a disabled domain
    blocked = writes_allowed(s)
    if blocked:
        raise HTTPException(409, blocked)
    pending = await run_in_threadpool(lambda: db.scalar(select(func.count()).select_from(ImportRow).where(
        ImportRow.job_id == j.id, ImportRow.excluded.is_(False), ImportRow.state == "pending")))
    if pending:
        raise HTTPException(409, "Some rows were changed. Run the check again before creating users.")
    j.status = "queued"
    await run_in_threadpool(db.commit)
    await request.app.state.arq.enqueue_job("execute", j.id)
    audit(user, "ad.import.execute_request", "import_job", str(j.id), ip=client_ip(request), domain_id=j.domain_id)
    return _job_out(j)


@router.get("/{job_id}/result")
def download_result(job_id: int, format: str = Query("csv", pattern="^(csv|xlsx)$"), db: Session = Depends(get_db),
                    user: AppUser = Depends(require_any("ad.import.check", "ad.import.create", "ad.import.view_all"))):
    j = _get_job(db, job_id, user)
    rows = db.scalars(select(ImportRow).where(ImportRow.job_id == j.id).order_by(ImportRow.row_no)).all()
    cols, data = svc.excel_table(rows) if format == "xlsx" else svc.result_table(j, rows)
    base = f"AD-Login-Result-{j.id}"
    if format == "xlsx":
        return Response(svc.to_xlsx(cols, data), headers={"Content-Disposition": f'attachment; filename="{base}.xlsx"'},
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return Response(svc.to_csv(cols, data), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{base}.csv"'})


@router.get("/{job_id}/passwords")
def download_passwords(job_id: int, request: Request, db: Session = Depends(get_db),
                       user: AppUser = Depends(require_any("ad.import.create"))):
    j = _get_job(db, job_id, user)
    if j.uploaded_by != user.id:
        raise HTTPException(403, "Only the person who ran the import can download its passwords.")
    data = svc.pop_passwords(j.id)
    if data is None:
        raise HTTPException(410, "Passwords were already downloaded or have expired (24 h).")
    j.has_passwords = False
    db.commit()
    audit(user, "ad.import.passwords_download", "import_job", str(j.id), {"count": len(data)}, ip=client_ip(request),
          domain_id=j.domain_id)
    cols = ["DisplayName", "Login", "UPN", "Password"]
    content = svc.to_xlsx(cols, [[svc._safe(d[c]) for c in cols] for d in data], "Passwords")
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="AD-Passwords-{j.id}.xlsx"'})


@router.delete("/{job_id}")
def delete_job(job_id: int, request: Request, db: Session = Depends(get_db),
               user: AppUser = Depends(require_any("ad.import.check", "ad.import.create"))):
    j = _get_job(db, job_id, user)
    if j.status in ("queued", "validating", "executing"):
        raise HTTPException(409, "The job is running.")
    db.delete(j)
    db.commit()
    audit(user, "ad.import.delete", "import_job", str(job_id), ip=client_ip(request), domain_id=j.domain_id)
    return {"ok": True}
