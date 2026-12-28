"""Executes an approved request against AD: recheck, create, verify, record GUID/SID, reconcile on retry."""

import logging

from sqlalchemy.orm import Session

from app.core.security import generate_password
from app.models import AdSettings, ProvisionRequest, SuggestionVersion
from app.services import secret_store, supervision, workflow
from app.services.ad.base import Directory, DirectoryError, NewUser, parent_dn, validate_inspection
from app.services.audit import audit

log = logging.getLogger(__name__)


class ProvisionBlocked(workflow.WorkflowError):
    pass


def writes_allowed(s: AdSettings) -> str | None:
    """Reason writes are blocked, or None. Real AD stays read-only until the checklist is confirmed."""
    if s.mode == "mock":
        return None
    if not s.inetorg_validated:
        return ("Production provisioning is disabled: the inetOrgPerson validation checklist has not been "
                "confirmed (Admin > Validation).")
    return None


def recheck_ad(d: Directory, v: SuggestionVersion, expected_guid: str | None) -> list[str]:
    """Uniqueness immediately before creation. An object that already is *our* object is not a conflict."""
    problems = []
    existing = d.find_by_sam(v.sam)
    if existing and existing.guid != expected_guid:
        problems.append(f"sAMAccountName '{v.sam}' now exists in AD.")
    if not existing:
        if d.attr_exists("sAMAccountName", v.sam):
            problems.append(f"sAMAccountName '{v.sam}' is used by a non-user object in AD.")
        if d.attr_exists("userPrincipalName", v.upn):
            problems.append(f"UPN '{v.upn}' already exists in AD.")
        if d.attr_exists("displayName", v.display_name):
            problems.append(f"Display name '{v.display_name}' already exists in AD.")
        if not d.ou_exists(v.ou_dn):
            problems.append(f"Target OU does not exist: {v.ou_dn}")
        elif d.cn_exists(v.ou_dn, v.display_name):
            problems.append(f"An object named '{v.display_name}' already exists in {v.ou_dn}.")
    return problems


def provision(db: Session, d: Directory, s: AdSettings, actor, request_id: int, ip: str = "") -> ProvisionRequest:
    """Run the whole provisioning step for one request. Safe to call again after a failure."""
    blocked = writes_allowed(s)
    if blocked:
        raise ProvisionBlocked(blocked, 403)

    req, v = workflow.claim_for_provisioning(db, actor, request_id)
    db.commit()  # the claim must be visible to concurrent callers before AD is touched
    target = f"{v.sam}@request:{req.id}"
    try:
        existing = d.find_by_sam(v.sam)
        if existing and req.ad_guid and existing.guid == req.ad_guid:
            guid, dn = existing.guid, existing.dn  # retry after a failed verification: reconcile, don't recreate
        else:
            problems = recheck_ad(d, v, None)
            if problems:
                raise DirectoryError(" ".join(problems))
            password = generate_password()
            given, sn = req.first_name, req.last_name
            group_dns = []
            for g in req.groups or []:
                gdn = d.resolve_group(g)
                if not gdn:
                    raise DirectoryError(f"Group not found or outside the allowed groups OU: {g}")
                group_dns.append(gdn)
            dn = d.create_user(NewUser(
                ou_dn=v.ou_dn, cn=v.display_name, sam=v.sam, upn=v.upn, display_name=v.display_name,
                given_name=given, sn=sn, password=password, must_change_password=True,
                mail=f"{v.sam}@{s.mail_domain}" if s.mail_domain else "",
                department=req.department, group_dns=group_dns, object_class=s.object_class,
                description=f"Request #{req.id}",
            ))
            secret_store.put(f"prov:{req.id}", password)
            del password
            created = d.find_by_sam(v.sam)
            guid = created.guid if created else ""
        info = d.inspect_user(v.sam)
        failed = [c for c in validate_inspection(info, s.object_class, True) if not c["ok"]]
        if info and parent_dn(info["dn"]).lower() != v.ou_dn.strip().lower():
            failed.append({"check": "account is in the target OU", "detail": info["dn"]})
        for g in req.groups or []:
            gdn = d.resolve_group(g)
            if gdn and gdn.lower() not in {x.lower() for x in (info or {}).get("groups", [])}:
                failed.append({"check": f"member of {g}", "detail": ""})
        if failed:
            names = "; ".join(c["check"] for c in failed)
            workflow.mark_failed(db, req, f"Verification failed: {names}", guid=guid or None,
                                 sid=(info or {}).get("sid"), dn=(info or {}).get("dn") or dn)
            db.commit()
            audit(actor, "request.provision", "request", target, {"verification_failed": names}, "failure", ip=ip)
            return req
        workflow.mark_provisioned(db, req, actor, guid=info["guid"], sid=info["sid"], dn=info["dn"],
                                  version_no=v.version_no)
        db.commit()
        audit(actor, "request.provision", "request", target,
              {"version": v.version_no, "dn": info["dn"], "guid": info["guid"]}, "success", ip=ip)
    except Exception as e:
        db.rollback()
        req = db.get(ProvisionRequest, request_id)
        msg = str(e) if isinstance(e, DirectoryError) else f"Unexpected error ({e.__class__.__name__})"
        workflow.mark_failed(db, req, msg)
        db.commit()
        log.warning("Provisioning of request %s failed: %s", request_id, msg)
        audit(actor, "request.provision", "request", target, {}, "failure", msg, ip=ip)
        return req

    # Outside the try above: a supervisor problem must never mark a created account as failed.
    if req.supervisor_username:
        warning = supervision.link_new_account(
            db, actor, domain_id=req.domain_id, username=req.supervisor_username, employee_sam=v.sam,
            employee_name=v.display_name, employee_guid=info["guid"])
        if warning:
            req.last_error = warning
            db.commit()
        audit(actor, "supervisor.assign", "user", v.sam, {"supervisor": req.supervisor_username, "request": req.id},
              "failure" if warning else "success", warning or "", ip=ip)
    return req
