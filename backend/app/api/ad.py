import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import client_ip, require, require_any, user_ou_scopes, user_permissions
from app.core.domains import domain_for
from app.core.security import generate_password
from app.db import get_db
from app.models import PasswordResetLog, ProvisionRequest, AppUser, UserTemplate
from app.services.ad import directory_for
from app.services import mailer, supervision, workflow
from app.services.ad.base import DirectoryError, dn_in_scope, group_cn
from app.services.ad.naming import NameResolver, NamingRules
from app.services.audit import audit
from app.services.provision_flow import writes_allowed
from app.services.provisioning import ProvisionInput, plan_user

router = APIRouter(prefix="/ad", tags=["active directory"])


def _ad_error(e: DirectoryError) -> HTTPException:
    return HTTPException(502, f"Active Directory: {e}")


@router.get("/name-check")
def name_check(
    first_name: str = Query(..., max_length=128),
    last_name: str = Query(..., max_length=128),
    display_name: str = Query("", max_length=256),
    domain_id: int | None = None,
    db: Session = Depends(get_db),
    user: AppUser = Depends(require("ad.user.namecheck")),
):
    s = domain_for(db, user, domain_id)
    display = display_name.strip() or f"{first_name.strip()} {last_name.strip()}".strip()
    try:
        with directory_for(db, s) as d:
            resolver = NameResolver(d, NamingRules.from_settings(s))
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
def search_users(q: str = Query(..., min_length=2, max_length=128), domain_id: int | None = None,
                 db: Session = Depends(get_db), user: AppUser = Depends(require("ad.user.view"))):
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            return [u.to_dict() for u in d.search_users(q.strip(), limit=100)]
    except DirectoryError as e:
        raise _ad_error(e)


@router.get("/users/{guid}")
def get_user(guid: str, domain_id: int | None = None, db: Session = Depends(get_db),
             user: AppUser = Depends(require("ad.user.view"))):
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            u = d.get_user(guid)
    except DirectoryError as e:
        raise _ad_error(e)
    if not u:
        raise HTTPException(404, "User not found.")
    return u.to_dict()


@router.get("/ous")
def list_ous(domain_id: int | None = None, db: Session = Depends(get_db),
             user: AppUser = Depends(require_any("ad.user.view", "ad.user.create"))):
    s = domain_for(db, user, domain_id)
    scopes = user_ou_scopes(user)
    try:
        with directory_for(db, s) as d:
            ous = d.list_ous()
    except DirectoryError as e:
        raise _ad_error(e)
    return [{**o, "in_scope": dn_in_scope(o["dn"], scopes)} for o in ous]


@router.get("/groups")
def list_groups(q: str = "", domain_id: int | None = None, db: Session = Depends(get_db),
                user: AppUser = Depends(require_any("ad.user.view", "ad.user.create"))):
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            groups = d.list_groups(q.strip(), limit=100)
            return [{**g, "manageable": d.manageable_group(g["dn"])} for g in groups]
    except DirectoryError as e:
        raise _ad_error(e)


# ---------------------------------------------------------------- group administration (create / edit / delete)
class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field("", max_length=1024)
    scope: str = "global"
    category: str = "security"


class GroupUpdate(BaseModel):
    group_dn: str = Field(min_length=3, max_length=512)
    name: str | None = Field(None, min_length=1, max_length=64)
    description: str | None = Field(None, max_length=1024)


def _group_references(db: Session, domain_id: int, dn: str, name: str) -> list[str]:
    """Open requests and templates that still name this group: changing or deleting it would break them."""
    keys = {dn.lower(), name.lower()}

    def hit(groups) -> bool:
        return any(str(g).strip().lower() in keys for g in (groups or []))

    out = []
    for r in db.scalars(select(ProvisionRequest).where(ProvisionRequest.domain_id == domain_id,
                                                       ProvisionRequest.status.notin_(["provisioned", "rejected"]))):
        if hit(r.groups):
            out.append(f"request #{r.id}")
    for t in db.scalars(select(UserTemplate)):
        if hit(t.groups):
            out.append(f"template '{t.name}'")
    return out


@router.post("/groups", status_code=201)
def create_group(body: GroupCreate, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("ad.group.admin"))):
    s = domain_for(db, user=actor, domain_id=domain_id)
    try:
        with directory_for(db, s) as d:
            dn = d.create_group(body.name.strip(), body.description.strip(), body.scope, body.category)
    except DirectoryError as e:
        audit(actor, "ad.group.create", "ad_group", body.name, {"domain": s.name}, "failure", str(e),
              ip=client_ip(request), domain_id=s.id)
        code = 409 if "already exists" in str(e) else 422 if "name" in e.raw.lower() else 502
        raise HTTPException(code, str(e) if code != 502 else f"Active Directory: {e}")
    audit(actor, "ad.group.create", "ad_group", dn, {"domain": s.name, "scope": body.scope, "category": body.category},
          ip=client_ip(request), domain_id=s.id)
    return {"dn": dn, "name": body.name.strip()}


@router.patch("/groups")
def update_group(body: GroupUpdate, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("ad.group.admin"))):
    s = domain_for(db, user=actor, domain_id=domain_id)
    if body.name is None and body.description is None:
        raise HTTPException(422, "Nothing to change.")
    try:
        with directory_for(db, s) as d:
            dn = d.resolve_group(body.group_dn)
            if not dn or not d.manageable_group(dn):
                raise HTTPException(403 if dn else 404, "This group cannot be changed from here." if dn else "Group not found.")
            renaming = body.name is not None and body.name.strip() != group_cn(dn)
            if renaming:
                refs = _group_references(db, s.id, dn, group_cn(dn))
                if refs:
                    raise HTTPException(409, "Renaming would break: " + ", ".join(refs[:5])
                                        + ". Edit those first, or change only the description.")
            new_dn = d.update_group(dn, body.name.strip() if body.name is not None else None,
                                    body.description.strip() if body.description is not None else None)
    except DirectoryError as e:
        audit(actor, "ad.group.update", "ad_group", body.group_dn, {"domain": s.name}, "failure", str(e),
              ip=client_ip(request), domain_id=s.id)
        raise HTTPException(409 if "already exists" in str(e) else 502, f"Active Directory: {e}")
    audit(actor, "ad.group.update", "ad_group", new_dn,
          {"domain": s.name, "from": dn, "renamed": renaming, "description_changed": body.description is not None},
          ip=client_ip(request), domain_id=s.id)
    return {"dn": new_dn}


@router.delete("/groups")
def delete_group(request: Request, group_dn: str = Query(..., max_length=512), force: bool = False,
                 domain_id: int | None = None, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("ad.group.admin"))):
    s = domain_for(db, user=actor, domain_id=domain_id)
    try:
        with directory_for(db, s) as d:
            dn = d.resolve_group(group_dn)
            if not dn:
                raise HTTPException(404, "Group not found.")
            if not d.manageable_group(dn):
                raise HTTPException(403, "This group cannot be deleted from here: it is outside the groups OU "
                                         "configured for this domain, or it is an administrative group.")
            refs = _group_references(db, s.id, dn, group_cn(dn))
            if refs:
                raise HTTPException(409, "Still used by " + ", ".join(refs[:5]) + ". Remove it there first.")
            info = d.group_info(dn) or {}
            count = int(info.get("member_count", 0))
            if count and not force:
                raise HTTPException(409, {"code": "GROUP_NOT_EMPTY", "member_count": count,
                                          "message": f"The group has {count} member(s). Confirm to delete it anyway."})
            d.delete_group(dn, force=force)
    except DirectoryError as e:
        audit(actor, "ad.group.delete", "ad_group", group_dn, {"domain": s.name}, "failure", str(e),
              ip=client_ip(request), domain_id=s.id)
        raise _ad_error(e)
    audit(actor, "ad.group.delete", "ad_group", dn, {"domain": s.name, "members_removed": count, "forced": force},
          ip=client_ip(request), domain_id=s.id)
    return {"deleted": dn, "members_removed": count}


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
    supervisor_username: str = Field("", max_length=64)


@router.post("/users")
def create_user(body: CreateUserIn, request: Request, domain_id: int | None = None,
                db: Session = Depends(get_db), actor: AppUser = Depends(require("ad.user.create"))):
    if "ad.user.create_direct" not in user_permissions(actor):
        raise HTTPException(403, "You cannot create accounts directly. Submit it under Requests for approval.")
    s = domain_for(db, actor, domain_id)
    blocked = writes_allowed(s)
    if blocked:
        raise HTTPException(409, blocked)
    template = db.get(UserTemplate, body.template_id) if body.template_id else None
    if body.template_id and not template:
        raise HTTPException(400, "Template not found.")
    try:  # checked before the account is created
        supervision.find_eligible(db, s.id, body.supervisor_username)
    except workflow.WorkflowError as e:
        raise HTTPException(e.status, e.message)
    try:
        with directory_for(db, s) as d:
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
                raise HTTPException(400, {"message": "Cannot build a username.", "check": check})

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
            created = d.find_by_sam(new_user.sam) if body.supervisor_username.strip() else None
    except DirectoryError as e:
        audit(actor, "ad.user.create", "ad_user", body.display_name, {"sam": body.sam}, "failure", str(e),
              ip=client_ip(request))
        raise _ad_error(e)
    audit(actor, "ad.user.create", "ad_user", dn, {"sam": new_user.sam, "groups": new_user.group_dns, "domain": s.name},
          ip=client_ip(request))
    if body.supervisor_username.strip():
        warning = supervision.link_new_account(
            db, actor, domain_id=s.id, username=body.supervisor_username, employee_sam=new_user.sam,
            employee_name=new_user.display_name, employee_guid=created.guid if created else None)
        audit(actor, "supervisor.assign", "user", new_user.sam, {"supervisor": body.supervisor_username},
              "failure" if warning else "success", warning or "", ip=client_ip(request))
        if warning:
            warnings.append(warning)
    return {
        "dn": dn,
        "sam": new_user.sam,
        "upn": new_user.upn,
        "display_name": new_user.display_name,
        "password": None if body.password else password,
        "must_change_password": new_user.must_change_password,
        "warnings": warnings,
    }


def _user_action(guid: str, db: Session, actor: AppUser, request: Request, action: str, fn,
                 domain_id: int | None = None) -> dict:
    s = domain_for(db, actor, domain_id)
    try:
        with directory_for(db, s) as d:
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


def _load_in_scope(d, guid: str, actor: AppUser):
    u = d.get_user(guid)
    if not u:
        raise HTTPException(404, "User not found.")
    if not dn_in_scope(u.dn, user_ou_scopes(actor)):
        raise HTTPException(403, "This user is outside your allowed OUs.")
    return u


def _groups_out(d, u) -> list[dict]:
    return [{"dn": g, "name": group_cn(g), "manageable": d.manageable_group(g)} for g in sorted(u.groups, key=str.lower)]


@router.get("/users/{guid}/profile")
def profile(guid: str, domain_id: int | None = None, db: Session = Depends(get_db),
            user: AppUser = Depends(require("ad.user.view"))):
    """One employee: live AD data plus what this application knows about them. Each section is only included
    when the caller holds the permission for that data."""
    s = domain_for(db, user, domain_id)
    try:
        with directory_for(db, s) as d:
            u = _load_in_scope(d, guid, user)
            groups = _groups_out(d, u)
    except DirectoryError as e:
        raise _ad_error(e)
    perms = user_permissions(user)
    out: dict = {"user": u.to_dict(), "groups": groups, "can_manage_groups": "ad.group.manage" in perms,
                 "domain": s.name, "supervisor": None, "requests": None, "resets": None}
    if "supervisor.view" in perms:
        cur = supervision.current_for_employee(db, s.id, u.sam)
        if cur and (cur.supervisor_id == user.id or perms & {"supervisor.manage", "audit.view"}):
            sup = db.get(AppUser, cur.supervisor_id)
            out["supervisor"] = {"username": sup.username if sup else "", "since": cur.effective_from}
    if "request.view" in perms:
        out["requests"] = [{"id": r.id, "status": r.status, "created_at": r.created_at}
                           for r in db.scalars(select(ProvisionRequest).where(
                               ProvisionRequest.domain_id == s.id, ProvisionRequest.ad_guid == u.guid)
                               .order_by(ProvisionRequest.id.desc()).limit(5))]
    if "audit.view" in perms:
        out["resets"] = [{"at": r.created_at, "by": r.requester_name, "scope": r.scope, "result": r.reset_result,
                          "delivery": r.delivery_result}
                         for r in db.scalars(select(PasswordResetLog).where(
                             PasswordResetLog.domain_id == s.id, PasswordResetLog.target_guid == u.guid)
                             .order_by(PasswordResetLog.id.desc()).limit(5))]
    return out


class GroupIn(BaseModel):
    group_dn: str = Field(min_length=3, max_length=512)


def _change_group(guid: str, group_dn: str, add: bool, request: Request, db: Session, actor: AppUser,
                  domain_id: int | None) -> dict:
    s = domain_for(db, actor, domain_id)
    action = "ad.group.add_member" if add else "ad.group.remove_member"
    try:
        with directory_for(db, s) as d:
            u = _load_in_scope(d, guid, actor)
            if not d.manageable_group(group_dn):
                raise HTTPException(403, "This group cannot be changed from here: it is outside the groups OU "
                                         "configured for this domain, or it is an administrative group.")
            if add and not d.resolve_group(group_dn):
                raise HTTPException(404, "Group not found.")
            member = group_dn.lower() in [g.lower() for g in u.groups]
            if add != member:  # already in the wanted state: nothing to write
                (d.add_to_group if add else d.remove_from_group)(guid, group_dn)
            updated = d.get_user(guid)
            groups = _groups_out(d, updated) if updated else []
    except DirectoryError as e:
        audit(actor, action, "ad_user", guid, {"group": group_dn, "domain": s.name}, "failure", str(e),
              ip=client_ip(request))
        raise _ad_error(e)
    audit(actor, action, "ad_user", u.dn, {"group": group_dn, "sam": u.sam, "domain": s.name,
                                           "changed": add != member}, ip=client_ip(request))
    return {"groups": groups, "changed": add != member}


@router.post("/users/{guid}/groups")
def add_to_group(guid: str, body: GroupIn, request: Request, domain_id: int | None = None,
                 db: Session = Depends(get_db), actor: AppUser = Depends(require("ad.group.manage"))):
    return _change_group(guid, body.group_dn.strip(), True, request, db, actor, domain_id)


@router.delete("/users/{guid}/groups")
def remove_from_group(guid: str, request: Request, group_dn: str = Query(..., max_length=512),
                      domain_id: int | None = None, db: Session = Depends(get_db),
                      actor: AppUser = Depends(require("ad.group.manage"))):
    return _change_group(guid, group_dn.strip(), False, request, db, actor, domain_id)


@router.get("/group-members")
def group_members(group_dn: str = Query(..., max_length=512), domain_id: int | None = None,
                  db: Session = Depends(get_db), user: AppUser = Depends(require("ad.user.view"))):
    s = domain_for(db, user, domain_id)
    scopes = user_ou_scopes(user)
    try:
        with directory_for(db, s) as d:
            dn = d.resolve_group(group_dn)
            if not dn:
                raise HTTPException(404, "Group not found.")
            members = [m for m in d.group_members(dn) if dn_in_scope(m.dn, scopes)]
            manageable = d.manageable_group(dn)
    except DirectoryError as e:
        raise _ad_error(e)
    return {"group": {"dn": dn, "name": group_cn(dn), "manageable": manageable},
            "members": [{"guid": m.guid, "sam": m.sam, "display_name": m.display_name, "enabled": m.enabled,
                         "department": m.department} for m in sorted(members, key=lambda m: m.display_name.lower())]}


@router.post("/users/{guid}/enable")
def enable_user(guid: str, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("ad.user.enable_disable"))):
    return _user_action(guid, db, actor, request, "ad.user.enable", lambda d: d.set_enabled(guid, True), domain_id)


@router.post("/users/{guid}/disable")
def disable_user(guid: str, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                 actor: AppUser = Depends(require("ad.user.enable_disable"))):
    return _user_action(guid, db, actor, request, "ad.user.disable", lambda d: d.set_enabled(guid, False), domain_id)


@router.post("/users/{guid}/unlock")
def unlock_user(guid: str, request: Request, domain_id: int | None = None, db: Session = Depends(get_db),
                actor: AppUser = Depends(require("ad.user.unlock"))):
    return _user_action(guid, db, actor, request, "ad.user.unlock", lambda d: d.unlock(guid), domain_id)


class UpdateUserIn(BaseModel):
    """Only the fields that are sent are changed; an empty string clears an optional one."""
    given_name: str | None = Field(None, max_length=64)
    sn: str | None = Field(None, max_length=64)
    display_name: str | None = Field(None, max_length=256)
    mail: str | None = Field(None, max_length=256)
    department: str | None = Field(None, max_length=64)
    title: str | None = Field(None, max_length=128)
    office: str | None = Field(None, max_length=128)
    phone: str | None = Field(None, max_length=64)
    mobile: str | None = Field(None, max_length=64)
    company: str | None = Field(None, max_length=64)
    employee_id: str | None = Field(None, max_length=16)
    description: str | None = Field(None, max_length=1024)


@router.patch("/users/{guid}")
def update_user(guid: str, body: UpdateUserIn, request: Request, domain_id: int | None = None,
                db: Session = Depends(get_db), actor: AppUser = Depends(require("ad.user.edit"))):
    s = domain_for(db, actor, domain_id)
    sent = {k: v.strip() for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if "display_name" in sent and not sent["display_name"]:
        raise HTTPException(422, "Display name cannot be empty.")
    if sent.get("mail") and not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", sent["mail"]):
        raise HTTPException(422, "Enter a valid e-mail address.")
    try:
        with directory_for(db, s) as d:
            u = _load_in_scope(d, guid, actor)
            changes = {k: v for k, v in sent.items() if v != getattr(u, k)}
            for key, attr, label in (("display_name", "displayName", "Display name"), ("mail", "mail", "E-mail")):
                new = changes.get(key)
                if new and new.lower() != getattr(u, key).lower() and d.attr_exists(attr, new):
                    raise HTTPException(409, f"{label} is already used by another account.")
            if changes:
                d.update_user(guid, changes)
            updated = d.get_user(guid)
    except DirectoryError as e:
        audit(actor, "ad.user.update", "ad_user", guid, {"domain": s.name}, "failure", str(e), ip=client_ip(request))
        raise _ad_error(e)
    if changes:
        audit(actor, "ad.user.update", "ad_user", u.dn,
              {"sam": u.sam, "domain": s.name, "changes": {k: [getattr(u, k), v] for k, v in changes.items()}},
              ip=client_ip(request))
    return {"user": updated.to_dict() if updated else None, "changed": sorted(changes)}


class ResetPasswordIn(BaseModel):
    password: str = ""
    must_change_password: bool = True


@router.post("/users/{guid}/reset-password")
def reset_password(guid: str, body: ResetPasswordIn, request: Request, domain_id: int | None = None,
                   db: Session = Depends(get_db),
                   actor: AppUser = Depends(require("ad.user.reset_password"))):
    """Sets the password, returns it to the administrator once, and e-mails it to the account's own address."""
    password = body.password or generate_password()
    target: dict = {}

    def do(d):
        u = d.get_user(guid)
        d.reset_password(guid, password, body.must_change_password)
        target.update(sam=u.sam, mail=u.mail.strip(), name=u.display_name)
        return {"username": u.sam, "password": password}

    out = _user_action(guid, db, actor, request, "ad.user.reset_password", do, domain_id)
    delivery = _mail_new_password(target, password, body.must_change_password)
    audit(actor, "ad.user.reset_password.mail", "ad_user", target["sam"],
          {"to": target["mail"], "status": delivery["status"]},
          "success" if delivery["status"] == "sent" else "failure", delivery["error"], ip=client_ip(request))
    return {**out, "mail": {"to": target["mail"], **delivery}}


def _mail_new_password(target: dict, password: str, must_change: bool) -> dict:
    """Never raises: the password is already changed, so the caller must still receive it."""
    if not target["mail"]:
        return {"status": "no_address", "error": ""}
    if not mailer.enabled():
        return {"status": "not_configured", "error": ""}
    body = (f"Hello {target['name']},\n\nYour password has been reset.\n\n"
            f"Username: {target['sam']}\nPassword: {password}\n\n"
            + ("You must change it the next time you sign in.\n" if must_change else "")
            + "Delete this message after signing in.\n")
    try:
        mailer.send(target["mail"], "Your new password", body)
    except mailer.MailError as e:
        return {"status": "failed", "error": str(e)}
    return {"status": "sent", "error": ""}
