from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import client_ip, require, require_any, user_ou_scopes
from app.core.security import generate_password
from app.db import get_db
from app.models import AppUser, UserTemplate
from app.services.ad import directory_for, load_ad_settings
from app.services.ad.base import DirectoryError, dn_in_scope
from app.services.ad.naming import NameResolver, NamingRules
from app.services.audit import audit
from app.services.provisioning import ProvisionInput, plan_user

router = APIRouter(prefix="/ad", tags=["active directory"])


def _ad_error(e: DirectoryError) -> HTTPException:
    return HTTPException(502, f"Active Directory: {e}")


@router.get("/name-check")
def name_check(
    first_name: str = Query(..., max_length=128),
    last_name: str = Query(..., max_length=128),
    display_name: str = Query("", max_length=256),
    db: Session = Depends(get_db),
    _=Depends(require("ad.user.namecheck")),
):
    display = display_name.strip() or f"{first_name.strip()} {last_name.strip()}".strip()
    try:
        with directory_for(db) as d:
            resolver = NameResolver(d, NamingRules.from_settings(load_ad_settings(db)))
            result, messages = resolver.check(first_name, last_name, display, reserve=False)
            matches = resolver.ad_display_matches(display) if display else []
    except DirectoryError as e:
        raise _ad_error(e)
    return {
        "result": result,
        "messages": messages,
        "existingMatches": [
            {"displayName": u.display_name, "sAMAccountName": u.sam, "ou": u.ou, "enabled": u.enabled,
             "department": u.department, "guid": u.guid}
            for u in matches[:50]
        ],
    }


@router.get("/users")
def search_users(q: str = Query(..., min_length=2, max_length=128), db: Session = Depends(get_db),
                 _=Depends(require("ad.user.view"))):
    try:
        with directory_for(db) as d:
            return [u.to_dict() for u in d.search_users(q.strip(), limit=100)]
    except DirectoryError as e:
        raise _ad_error(e)


@router.get("/users/{guid}")
def get_user(guid: str, db: Session = Depends(get_db), _=Depends(require("ad.user.view"))):
    try:
        with directory_for(db) as d:
            u = d.get_user(guid)
    except DirectoryError as e:
        raise _ad_error(e)
    if not u:
        raise HTTPException(404, "User not found.")
    return u.to_dict()


@router.get("/ous")
def list_ous(db: Session = Depends(get_db), user: AppUser = Depends(require_any("ad.user.view", "ad.user.create"))):
    scopes = user_ou_scopes(user)
    try:
        with directory_for(db) as d:
            ous = d.list_ous()
    except DirectoryError as e:
        raise _ad_error(e)
    return [{**o, "in_scope": dn_in_scope(o["dn"], scopes)} for o in ous]


@router.get("/groups")
def list_groups(q: str = "", db: Session = Depends(get_db),
                _=Depends(require_any("ad.user.view", "ad.user.create"))):
    try:
        with directory_for(db) as d:
            return d.list_groups(q.strip(), limit=100)
    except DirectoryError as e:
        raise _ad_error(e)


class CreateUserIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=128)
    last_name: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=256)
    sam: str = Field("", max_length=20)
    ou_dn: str = ""
    template_id: int | None = None
    email: str = ""
    department: str = ""
    title: str = ""
    office: str = ""
    phone: str = ""
    mobile: str = ""
    company: str = ""
    employee_id: str = ""
    description: str = ""
    groups: list[str] = []
    password: str = ""
    must_change_password: bool | None = None


@router.post("/users")
def create_user(body: CreateUserIn, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("ad.user.create"))):
    s = load_ad_settings(db)
    template = db.get(UserTemplate, body.template_id) if body.template_id else None
    if body.template_id and not template:
        raise HTTPException(400, "Template not found.")
    try:
        with directory_for(db) as d:
            resolver = NameResolver(d, NamingRules.from_settings(s))
            check, _ = resolver.check(body.first_name, body.last_name, body.display_name, reserve=False)
            display = body.display_name.strip()
            sam = body.sam.strip() or check.get("SuggestedLogin", "")
            conflicts = {}
            if check.get("DisplayNameExists") == "Yes":
                conflicts["display_name"] = check.get("SuggestedDisplayName")
            if body.sam.strip() and d.attr_exists("sAMAccountName", sam):
                conflicts["sam"] = check.get("SuggestedLogin")
            if conflicts:
                raise HTTPException(409, {"message": "Name already in use.", "suggestions": conflicts, "check": check})
            if not sam:
                raise HTTPException(400, {"message": "Cannot build a logon name.", "check": check})

            password = body.password or generate_password()
            inp = ProvisionInput(
                first_name=body.first_name, last_name=body.last_name, display_name=display, sam=sam,
                ou_dn=body.ou_dn, template=template, email=body.email, department=body.department,
                title=body.title, office=body.office, phone=body.phone, mobile=body.mobile, company=body.company,
                employee_id=body.employee_id, description=body.description, groups=body.groups,
                password=password, must_change_password=body.must_change_password,
            )
            new_user, errors, warnings = plan_user(d, s, inp, user_ou_scopes(actor), check_names=True)
            if errors:
                raise HTTPException(400, {"message": "Cannot create user.", "errors": errors})
            dn = d.create_user(new_user)
    except DirectoryError as e:
        audit(actor, "ad.user.create", "ad_user", body.display_name, {"sam": body.sam}, "failure", str(e),
              ip=client_ip(request))
        raise _ad_error(e)
    audit(actor, "ad.user.create", "ad_user", dn, {"sam": new_user.sam, "groups": new_user.group_dns},
          ip=client_ip(request))
    return {
        "dn": dn,
        "sam": new_user.sam,
        "upn": new_user.upn,
        "display_name": new_user.display_name,
        "password": None if body.password else password,
        "must_change_password": new_user.must_change_password,
        "warnings": warnings,
    }


def _user_action(guid: str, db: Session, actor: AppUser, request: Request, action: str, fn) -> dict:
    try:
        with directory_for(db) as d:
            u = d.get_user(guid)
            if not u:
                raise HTTPException(404, "User not found.")
            if not dn_in_scope(u.dn, user_ou_scopes(actor)):
                raise HTTPException(403, "This user is outside your allowed OUs.")
            extra = fn(d) or {}
            updated = d.get_user(guid)
    except DirectoryError as e:
        audit(actor, action, "ad_user", guid, result="failure", message=str(e), ip=client_ip(request))
        raise _ad_error(e)
    audit(actor, action, "ad_user", u.dn, {"sam": u.sam}, ip=client_ip(request))
    return {"user": updated.to_dict() if updated else None, **extra}


@router.post("/users/{guid}/enable")
def enable_user(guid: str, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("ad.user.enable_disable"))):
    return _user_action(guid, db, actor, request, "ad.user.enable", lambda d: d.set_enabled(guid, True))


@router.post("/users/{guid}/disable")
def disable_user(guid: str, request: Request, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("ad.user.enable_disable"))):
    return _user_action(guid, db, actor, request, "ad.user.disable", lambda d: d.set_enabled(guid, False))


@router.post("/users/{guid}/unlock")
def unlock_user(guid: str, request: Request, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("ad.user.unlock"))):
    return _user_action(guid, db, actor, request, "ad.user.unlock", lambda d: d.unlock(guid))


class ResetPasswordIn(BaseModel):
    password: str = ""
    must_change_password: bool = True


@router.post("/users/{guid}/reset-password")
def reset_password(guid: str, body: ResetPasswordIn, request: Request, db: Session = Depends(get_db),
                   actor: AppUser = Depends(require("ad.user.reset_password"))):
    password = body.password or generate_password()

    def do(d):
        d.reset_password(guid, password, body.must_change_password)
        return {"password": None if body.password else password}

    return _user_action(guid, db, actor, request, "ad.user.reset_password", do)
