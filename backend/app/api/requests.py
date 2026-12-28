"""Provisioning workflow API. Every endpoint checks permission, OU scope and workflow state on the server."""

from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.clock import utcnow
from app.core.config import settings
from app.core.deps import client_ip, require, user_ou_scopes
from app.core.domains import accessible_domains, can_use_domain, domain_for
from app.db import get_db
from app.models import AppUser, ProvisionRequest, RequestDecision, SuggestionVersion
from app.services import imports as imp
from app.services import provision_flow, secret_store, supervision, workflow
from app.services.ad import directory_for, load_ad_settings
from app.services.ad.base import DirectoryError, dn_in_scope, validate_inspection
from app.services.ad.naming import NameResolver, NamingRules
from app.services.audit import audit

router = APIRouter(prefix="/requests", tags=["provisioning workflow"])
validation_router = APIRouter(prefix="/validation", tags=["inetOrgPerson validation"])


def _wf(e: workflow.WorkflowError) -> HTTPException:
    return HTTPException(e.status, e.message)


def _ad(e: DirectoryError) -> HTTPException:
    return HTTPException(502, f"Active Directory: {e}")


def _version_out(v: SuggestionVersion) -> dict:
    return {"version_no": v.version_no, "display_name": v.display_name, "sam": v.sam, "upn": v.upn,
            "ou_dn": v.ou_dn, "comment": v.comment, "created_by": v.created_by_name, "created_at": v.created_at}


def _req_out(r: ProvisionRequest, detail: bool = False, decisions: list[RequestDecision] | None = None) -> dict:
    cur = workflow.current_version(r)
    out = {
        "id": r.id, "domain_id": r.domain_id, "status": r.status, "first_name": r.first_name, "last_name": r.last_name, "team": r.team,
        "department": r.department, "employee_type": r.employee_type, "supervisor_username": r.supervisor_username,
        "groups": r.groups, "current_version": r.current_version, "approved_version": r.approved_version,
        "current": _version_out(cur) if cur else None, "created_by": r.created_by_name, "created_at": r.created_at,
        "batch_ref": r.batch_ref, "ad_dn": r.ad_dn, "ad_guid": r.ad_guid, "ad_sid": r.ad_sid,
        "provisioned_at": r.provisioned_at, "provisioned_by": r.provisioned_by, "attempts": r.attempts,
        "last_error": r.last_error,
    }
    if detail:
        out["versions"] = [_version_out(v) for v in r.versions]
        out["decisions"] = [
            {"action": d.action, "version_no": d.version_no, "actor": d.actor_name, "reason": d.reason,
             "valid": d.superseded_at is None, "at": d.created_at} for d in (decisions or [])
        ]
    return out


def _load(db: Session, request_id: int, user: AppUser) -> ProvisionRequest:
    """The request, if it exists and belongs to a domain the caller may use (same 404 otherwise)."""
    r = db.get(ProvisionRequest, request_id)
    if not r or not can_use_domain(db, user, r.domain_id):
        raise HTTPException(404, "Request not found.")
    return r


def _ctx(db: Session, r: ProvisionRequest):
    """Settings of the request's own domain: AD is always reached through this, never the default domain."""
    return load_ad_settings(db, r.domain_id)


def _check_scope(user: AppUser, ou_dn: str) -> None:
    if not dn_in_scope(ou_dn, user_ou_scopes(user)):
        raise HTTPException(403, "The target OU is outside your allowed scope.")


# ---------------------------------------------------------------------------
@router.get("")
def list_requests(status: str = "", q: str = Query("", max_length=100), page: int = Query(1, ge=1),
                  page_size: int = Query(25, ge=1, le=100), domain_id: int | None = None,
                  db: Session = Depends(get_db), user: AppUser = Depends(require("request.view"))):
    if domain_id is not None:
        domain_for(db, user, domain_id, allow_inactive=True)  # 404 unless the caller may use it
        stmt = select(ProvisionRequest).where(ProvisionRequest.domain_id == domain_id)
    else:
        stmt = select(ProvisionRequest).where(ProvisionRequest.domain_id.in_(
            [d.id for d in accessible_domains(db, user, include_inactive=True)]))
    if status:
        stmt = stmt.where(ProvisionRequest.status == status)
    if q.strip():
        like = f"%{q.strip().lower()}%"
        stmt = stmt.outerjoin(SuggestionVersion, (SuggestionVersion.request_id == ProvisionRequest.id)
                              & (SuggestionVersion.version_no == ProvisionRequest.current_version)).where(or_(
            func.lower(ProvisionRequest.first_name).like(like), func.lower(ProvisionRequest.last_name).like(like),
            func.lower(SuggestionVersion.sam).like(like), func.lower(SuggestionVersion.display_name).like(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(ProvisionRequest.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return {"total": total, "page": page, "items": [_req_out(r) for r in rows]}


@router.get("/{request_id}")
def get_request(request_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require("request.view"))):
    r = _load(db, request_id, user)
    decisions = db.scalars(select(RequestDecision).where(RequestDecision.request_id == r.id)
                           .order_by(RequestDecision.id)).all()
    return _req_out(r, True, decisions)


class RequestIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=128)
    last_name: str = Field(min_length=1, max_length=128)
    display_name: str = Field("", max_length=256)
    team: str = Field("", max_length=128)
    department: str = Field("", max_length=128)
    employee_type: str = Field("", max_length=64)
    supervisor_username: str = Field("", max_length=64)
    ou_dn: str = Field("", max_length=512)
    groups: list[str] = Field(default_factory=list, max_length=30)


def _open_reservations(db: Session, resolver: NameResolver, domain_id: int) -> None:
    """Names already claimed by open requests must not be suggested again."""
    rows = db.execute(select(SuggestionVersion.display_name, SuggestionVersion.sam)
                      .join(ProvisionRequest, (SuggestionVersion.request_id == ProvisionRequest.id)
                            & (SuggestionVersion.version_no == ProvisionRequest.current_version))
                      .where(ProvisionRequest.domain_id == domain_id,
                             ProvisionRequest.status.in_(workflow.OPEN_STATES | {workflow.PROVISIONED})))
    for display, sam in rows:
        resolver.reserved_display.add(display.lower())
        resolver.reserved_login.add(sam.lower())


def _suggest(resolver: NameResolver, s, first: str, last: str, display: str) -> tuple[str, str, str]:
    display = display.strip() or f"{first.strip()} {last.strip()}"
    res, msgs = resolver.check(first, last, display)
    if res["Status"] not in ("Available", "Suggested"):
        raise workflow.WorkflowError("; ".join(msgs) or res["Status"], 422)
    sam = res["SuggestedLogin"]
    upn = f"{sam}@{s.upn_suffix}" if s.upn_suffix else sam
    return res["SuggestedDisplayName"], sam, upn


@router.post("", status_code=201)
def create_request(body: RequestIn, request: Request, domain_id: int | None = None,
                   db: Session = Depends(get_db), user: AppUser = Depends(require("request.create"))):
    s = domain_for(db, user, domain_id)
    ou = body.ou_dn.strip() or s.default_ou
    _check_scope(user, ou)
    try:
        sup = supervision.find_eligible(db, s.id, body.supervisor_username)
        with directory_for(db, s) as d:
            resolver = NameResolver(d, NamingRules.from_settings(s))
            _open_reservations(db, resolver, s.id)
            display, sam, upn = _suggest(resolver, s, body.first_name, body.last_name, body.display_name)
        req = workflow.create_request(
            db, user, domain_id=s.id, first_name=body.first_name, last_name=body.last_name, display_name=display, sam=sam, upn=upn,
            ou_dn=ou, team=body.team, department=body.department, employee_type=body.employee_type,
            supervisor_username=sup.username if sup else "", groups=body.groups)
        db.commit()
    except DirectoryError as e:
        raise _ad(e)
    except workflow.WorkflowError as e:
        db.rollback()
        raise _wf(e)
    audit(user, "request.create", "request", str(req.id), {"sam": sam}, ip=client_ip(request), domain_id=req.domain_id)
    return _req_out(req)


@router.post("/upload", status_code=201)
async def upload_requests(request: Request, file: UploadFile = File(...), domain_id: int | None = None,
                          db: Session = Depends(get_db), user: AppUser = Depends(require("request.create"))):
    content = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    try:
        rows = await run_in_threadpool(imp.parse_upload, content, file.filename or "upload",
                                       imp.WORKFLOW_REQUIRED, imp.WORKFLOW_COLUMNS)
    except imp.ImportFileError as e:
        raise HTTPException(400, str(e))
    s = domain_for(db, user, domain_id)
    batch = f"{utcnow():%Y%m%d%H%M%S}-{user.id}"
    results, seen = [], set()
    try:
        with directory_for(db, s) as d:
            resolver = NameResolver(d, NamingRules.from_settings(s))
            _open_reservations(db, resolver, s.id)
            for i, row in enumerate(rows, start=2):  # row 1 is the header
                first, last = row.get("FirstName", ""), row.get("LastName", "")
                key = (first.lower(), last.lower(), row.get("Team", "").lower(), row.get("Department", "").lower())
                try:
                    if key in seen:
                        raise workflow.WorkflowError("Duplicate of an earlier row in this file.", 409)
                    seen.add(key)
                    ou = row.get("OU", "").strip() or s.default_ou
                    _check_scope(user, ou)
                    sup = supervision.find_eligible(db, s.id, row.get("Supervisor", ""))
                    display, sam, upn = _suggest(resolver, s, first, last, row.get("DisplayName", ""))
                    groups = [g.strip() for g in row.get("Groups", "").replace(";", ",").split(",") if g.strip()]
                    with db.begin_nested():
                        req = workflow.create_request(
                            db, user, domain_id=s.id, first_name=first, last_name=last, display_name=display, sam=sam, upn=upn,
                            ou_dn=ou, team=row.get("Team", ""), department=row.get("Department", ""),
                            employee_type=row.get("EmployeeType", ""), supervisor_username=sup.username if sup else "",
                            groups=groups, batch_ref=batch)
                    results.append({"row": i, "ok": True, "request_id": req.id, "sam": sam, "display_name": display})
                except (workflow.WorkflowError, HTTPException) as e:
                    msg = e.message if isinstance(e, workflow.WorkflowError) else e.detail
                    results.append({"row": i, "ok": False, "error": msg})
        db.commit()
    except DirectoryError as e:
        db.rollback()
        raise _ad(e)
    created = sum(1 for r in results if r["ok"])
    audit(user, "request.upload", "request", batch, {"rows": len(rows), "created": created}, ip=client_ip(request),
          domain_id=s.id)
    return {"batch_ref": batch, "domain_id": s.id, "total": len(rows), "created": created, "failed": len(rows) - created,
            "rows": results}


class VersionIn(BaseModel):
    display_name: str = Field(max_length=256)
    sam: str = Field(max_length=64)
    upn: str = Field(max_length=256)
    ou_dn: str = Field(max_length=512)
    comment: str = Field("", max_length=2000)


@router.get("/{request_id}/suggest")
def regenerate(request_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require("request.soc_edit"))):
    """Fresh suggestion from current AD state (does not create a version)."""
    r = _load(db, request_id, user)
    s = _ctx(db, r)
    try:
        with directory_for(db, s) as d:
            resolver = NameResolver(d, NamingRules.from_settings(s))
            _open_reservations(db, resolver, r.domain_id)
            cur = workflow.current_version(r)
            resolver.reserved_display.discard(cur.display_name.lower())
            resolver.reserved_login.discard(cur.sam.lower())
            display, sam, upn = _suggest(resolver, s, r.first_name, r.last_name, "")
    except DirectoryError as e:
        raise _ad(e)
    except workflow.WorkflowError as e:
        raise _wf(e)
    return {"display_name": display, "sam": sam, "upn": upn}


def _availability(db: Session, r: ProvisionRequest, v: SuggestionVersion) -> list[str]:
    problems = workflow.db_conflicts(db, r, v)
    with directory_for(db, _ctx(db, r)) as d:
        existing = d.find_by_sam(v.sam)
        if existing and existing.guid != r.ad_guid:
            problems.append(f"sAMAccountName '{v.sam}' exists in AD.")
        if d.attr_exists("userPrincipalName", v.upn) and not (existing and existing.guid == r.ad_guid):
            problems.append(f"UPN '{v.upn}' exists in AD.")
        if not r.ad_guid and d.attr_exists("displayName", v.display_name):
            problems.append(f"Display name '{v.display_name}' exists in AD.")
        if not d.ou_exists(v.ou_dn):
            problems.append(f"Target OU does not exist: {v.ou_dn}")
    return problems


@router.post("/{request_id}/check")
def check_availability(request_id: int, db: Session = Depends(get_db),
                       user: AppUser = Depends(require("request.soc_edit"))):
    r = _load(db, request_id, user)
    try:
        problems = _availability(db, r, workflow.current_version(r))
    except DirectoryError as e:
        raise _ad(e)
    return {"available": not problems, "problems": problems, "version": r.current_version}


@router.post("/{request_id}/versions", status_code=201)
def new_version(request_id: int, body: VersionIn, request: Request, db: Session = Depends(get_db),
                user: AppUser = Depends(require("request.soc_edit"))):
    _load(db, request_id, user)
    _check_scope(user, body.ou_dn)
    try:
        r = workflow.edit_suggestion(db, user, request_id, display_name=body.display_name, sam=body.sam.strip(),
                                     upn=body.upn.strip(), ou_dn=body.ou_dn.strip(), comment=body.comment)
        db.commit()
    except workflow.WorkflowError as e:
        db.rollback()
        raise _wf(e)
    audit(user, "request.edit", "request", str(request_id), {"version": r.current_version}, ip=client_ip(request))
    return _req_out(r)


class VersionRef(BaseModel):
    version_no: int


class Reason(BaseModel):
    reason: str = Field(max_length=2000)


class RejectIn(VersionRef, Reason):
    pass


def _step(db, request, user, action, fn, details=None):
    try:
        r = fn()
        db.commit()
    except workflow.WorkflowError as e:
        db.rollback()
        audit(user, f"request.{action}", "request", "", details or {}, "failure", e.message, ip=client_ip(request))
        raise _wf(e)
    audit(user, f"request.{action}", "request", str(r.id), details or {}, ip=client_ip(request), domain_id=r.domain_id)
    return _req_out(r)


@router.post("/{request_id}/submit")
def submit(request_id: int, request: Request, db: Session = Depends(get_db),
           user: AppUser = Depends(require("request.soc_edit"))):
    r = _load(db, request_id, user)
    try:
        conflicts = _availability(db, r, workflow.current_version(r))
    except DirectoryError as e:
        raise _ad(e)
    return _step(db, request, user, "submit",
                 lambda: workflow.submit_to_production(db, user, request_id, conflicts),
                 {"version": r.current_version})


@router.post("/{request_id}/confirm")
def confirm(request_id: int, body: VersionRef, request: Request, db: Session = Depends(get_db),
            user: AppUser = Depends(require("request.confirm"))):
    _load(db, request_id, user)
    return _step(db, request, user, "confirm", lambda: workflow.confirm(db, user, request_id, body.version_no),
                 {"version": body.version_no})


@router.post("/{request_id}/return")
def return_(request_id: int, body: Reason, request: Request, db: Session = Depends(get_db),
            user: AppUser = Depends(require("request.confirm"))):
    _load(db, request_id, user)
    return _step(db, request, user, "return", lambda: workflow.return_to_soc(db, user, request_id, body.reason))


@router.post("/{request_id}/approve")
def approve(request_id: int, body: VersionRef, request: Request, db: Session = Depends(get_db),
            user: AppUser = Depends(require("request.approve"))):
    _load(db, request_id, user)
    return _step(db, request, user, "approve", lambda: workflow.approve(db, user, request_id, body.version_no),
                 {"version": body.version_no})


@router.post("/{request_id}/reject")
def reject(request_id: int, body: RejectIn, request: Request, db: Session = Depends(get_db),
           user: AppUser = Depends(require("request.approve"))):
    _load(db, request_id, user)
    return _step(db, request, user, "reject",
                 lambda: workflow.reject(db, user, request_id, body.version_no, body.reason),
                 {"version": body.version_no})


@router.post("/{request_id}/provision")
def provision(request_id: int, request: Request, db: Session = Depends(get_db),
              user: AppUser = Depends(require("request.provision"))):
    r = _load(db, request_id, user)
    cur = workflow.current_version(r)
    _check_scope(user, cur.ou_dn)
    s = domain_for(db, user, r.domain_id)  # also refuses a disabled domain
    try:
        with directory_for(db, s) as d:
            r = provision_flow.provision(db, d, s, user, request_id, ip=client_ip(request))
    except workflow.WorkflowError as e:
        raise _wf(e)
    except DirectoryError as e:
        raise _ad(e)
    return _req_out(r)


@router.get("/{request_id}/initial-password")
def initial_password(request_id: int, request: Request, db: Session = Depends(get_db),
                     user: AppUser = Depends(require("request.provision"))):
    """One-time hand-over of the generated initial password (expires after one hour, deleted on read)."""
    r = _load(db, request_id, user)
    if r.status != workflow.PROVISIONED:
        raise HTTPException(409, "Request is not provisioned.")
    pw = secret_store.pop(f"prov:{request_id}")
    audit(user, "request.password_view", "request", str(request_id), {"available": bool(pw)}, ip=client_ip(request),
          domain_id=r.domain_id)
    if not pw:
        raise HTTPException(410, "The initial password was already retrieved or has expired. Use a password reset.")
    return {"password": pw}


# ---------------------------------------------------------------------------
# inetOrgPerson validation checklist
# ---------------------------------------------------------------------------
MANUAL_CHECKS = ["authentication", "password_set", "enable_disable", "group_membership", "must_change_at_logon"]


@validation_router.get("/status")
def validation_status(domain_id: int | None = None, db: Session = Depends(get_db),
                      user: AppUser = Depends(require("ad.validation.manage"))):
    """Whether production writes are released for the domain. Does not touch the directory."""
    s = domain_for(db, user, domain_id, allow_inactive=True)
    return {"validated": s.inetorg_validated, "by": s.inetorg_validated_by, "at": s.inetorg_validated_at,
            "object_class": s.object_class, "domain": s.name}


@validation_router.get("/inspect")
def inspect(sam: str = Query(..., max_length=64), domain_id: int | None = None, db: Session = Depends(get_db),
            user: AppUser = Depends(require("ad.validation.manage"))):
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            info = d.inspect_user(sam)
    except DirectoryError as e:
        raise _ad(e)
    checks = validate_inspection(info, s.object_class, expect_must_change=False)
    return {"sam": sam, "info": info, "checks": checks, "all_ok": all(c["ok"] for c in checks),
            "manual_checks": MANUAL_CHECKS, "validated": s.inetorg_validated, "domain": s.name}


class ValidationConfirm(BaseModel):
    sam: str = Field(max_length=64)
    confirmed_manual: list[str]


@validation_router.post("/confirm")
def confirm_validation(body: ValidationConfirm, request: Request, domain_id: int | None = None,
                       db: Session = Depends(get_db), user: AppUser = Depends(require("ad.validation.manage"))):
    """Releases production writes. Re-runs the automated checks itself: the client's claim is not trusted."""
    missing = [c for c in MANUAL_CHECKS if c not in body.confirmed_manual]
    if missing:
        raise HTTPException(422, f"Manual checks not confirmed: {', '.join(missing)}")
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            info = d.inspect_user(body.sam)
    except DirectoryError as e:
        raise _ad(e)
    failed = [c["check"] for c in validate_inspection(info, s.object_class, expect_must_change=False) if not c["ok"]]
    if failed:
        raise HTTPException(409, f"Automated checks failed: {', '.join(failed)}")
    s.inetorg_validated, s.inetorg_validated_by, s.inetorg_validated_at = True, user.username, utcnow()
    db.commit()
    audit(user, "validation.confirm", "ad_settings", body.sam,
          {"object_class": s.object_class, "domain": s.name}, ip=client_ip(request))
    return {"validated": True, "by": user.username}


@validation_router.post("/revoke")
def revoke_validation(request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                      user: AppUser = Depends(require("ad.validation.manage"))):
    s = domain_for(db, user, domain_id, allow_inactive=True)
    s.inetorg_validated = False
    db.commit()
    audit(user, "validation.revoke", "ad_settings", "", {"domain": s.name}, ip=client_ip(request))
    return {"validated": False}
