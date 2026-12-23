"""Report catalogue over the synchronised directory and the application's own records.

Every report: declares the permission it needs, validates its parameters, is limited to one domain and (for user
data) to the caller's OU scope, and yields plain string rows. Cells go through `_safe` so a value that starts
with = + - @ cannot become a spreadsheet formula.
"""

import io
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import user_ou_scopes
from app.models import (
    AdSettings,
    DirectoryUser,
    PasswordResetLog,
    ProvisionRequest,
    RequestDecision,
    SuggestionVersion,
    SupervisorAssignment,
    SyncRun,
    AppUser,
)
from app.services.ad.base import PRIVILEGED_GROUPS
from app.services.imports import _safe, to_csv, to_xlsx

MAX_ROWS = 50_000
PDF_MAX_ROWS = 2_000
class ReportError(Exception):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message, self.status = message, status


# ---------------------------------------------------------------- shared helpers
def scope_filter(stmt, user: AppUser):
    """Restrict DirectoryUser rows to the caller's OU scope (None = unrestricted)."""
    scopes = user_ou_scopes(user)
    if scopes is None:
        return stmt
    like = [func.lower(DirectoryUser.dn).like(
        "%," + s.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"), escape="\\")
        for s in scopes if s.strip()]
    return stmt.where(or_(*like)) if like else stmt.where(DirectoryUser.id < 0)


def last_sync(db: Session, domain_id: int) -> datetime | None:
    return db.scalar(select(SyncRun.finished_at).where(SyncRun.domain_id == domain_id, SyncRun.status == "success")
                     .order_by(SyncRun.id.desc()).limit(1))


def _cn(dn: str) -> str:
    first = dn.split(",", 1)[0]
    return first[3:] if first.lower().startswith("cn=") else first


def privileged_groups_of(u: DirectoryUser) -> list[str]:
    return sorted(n for n in (_cn(g) for g in (u.groups or [])) if n.lower() in PRIVILEGED_GROUPS)


def _ou(dn: str) -> str:
    return dn.split(",", 1)[1] if "," in dn else ""


def _state(u: DirectoryUser) -> str:
    if u.deleted_at:
        return "removed"
    if u.locked:
        return "locked"
    return "enabled" if u.enabled else "disabled"


def _dt(v) -> str:
    return v.strftime("%Y-%m-%d %H:%M") if v else ""


def _int_param(p: dict, name: str, default: int, lo: int, hi: int) -> int:
    raw = p.get(name)
    if raw in (None, ""):
        return default
    try:
        v = int(raw)
    except ValueError:
        raise ReportError(f"{name} must be a whole number.")
    if not lo <= v <= hi:
        raise ReportError(f"{name} must be between {lo} and {hi}.")
    return v


def _date_param(p: dict, name: str) -> datetime | None:
    raw = p.get(name)
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d")
    except ValueError:
        raise ReportError(f"{name} must be a date like 2026-01-31.")


def _users(db, s: AdSettings, user, *, removed: bool = False):
    stmt = select(DirectoryUser).where(DirectoryUser.domain_id == s.id)
    stmt = stmt.where(DirectoryUser.deleted_at.is_not(None) if removed else DirectoryUser.deleted_at.is_(None))
    return scope_filter(stmt, user)


USER_COLS = ["Login", "Display name", "Email", "Department", "Title", "Company", "State", "OU", "Last logon",
             "Created", "Groups"]


def _user_row(u: DirectoryUser) -> list:
    return [u.sam, u.display_name, u.mail, u.department, u.title, u.company, _state(u), _ou(u.dn), _dt(u.last_logon),
            _dt(u.when_created), "; ".join(_cn(g) for g in (u.groups or []))]


# ---------------------------------------------------------------- reports
def r_users(db, s, user, p):
    state = p.get("state", "")
    if state not in ("", "enabled", "disabled", "locked", "removed"):
        raise ReportError("state must be enabled, disabled, locked or removed.")
    stmt = _users(db, s, user, removed=state == "removed")
    if state == "enabled":
        stmt = stmt.where(DirectoryUser.enabled.is_(True))
    elif state == "disabled":
        stmt = stmt.where(DirectoryUser.enabled.is_(False))
    elif state == "locked":
        stmt = stmt.where(DirectoryUser.locked.is_(True))
    if p.get("department"):
        stmt = stmt.where(func.lower(DirectoryUser.department).like(f"%{p['department'].lower()}%"))
    return USER_COLS, [_user_row(u) for u in db.scalars(stmt.order_by(DirectoryUser.display_name).limit(MAX_ROWS + 1))]


def r_stale(db, s, user, p):
    days = _int_param(p, "days", 90, 7, 3650)
    cut = datetime.utcnow() - timedelta(days=days)
    stmt = _users(db, s, user).where(DirectoryUser.enabled.is_(True), DirectoryUser.last_logon.is_not(None),
                                     DirectoryUser.last_logon < cut)
    cols = ["Login", "Display name", "Department", "Last logon", "Days since logon", "OU"]
    rows = [[u.sam, u.display_name, u.department, _dt(u.last_logon), (datetime.utcnow() - u.last_logon).days,
             _ou(u.dn)] for u in db.scalars(stmt.order_by(DirectoryUser.last_logon).limit(MAX_ROWS + 1))]
    return cols, rows


def r_never(db, s, user, p):
    days = _int_param(p, "days", 30, 1, 3650)
    cut = datetime.utcnow() - timedelta(days=days)
    stmt = _users(db, s, user).where(DirectoryUser.enabled.is_(True), DirectoryUser.last_logon.is_(None),
                                     or_(DirectoryUser.when_created.is_(None), DirectoryUser.when_created < cut))
    cols = ["Login", "Display name", "Department", "Created", "OU"]
    return cols, [[u.sam, u.display_name, u.department, _dt(u.when_created), _ou(u.dn)]
                  for u in db.scalars(stmt.order_by(DirectoryUser.when_created).limit(MAX_ROWS + 1))]


def r_privileged(db, s, user, p):
    cols = ["Login", "Display name", "State", "Privileged groups", "Last logon", "OU"]
    rows = []
    for u in db.scalars(_users(db, s, user).order_by(DirectoryUser.display_name)):
        g = privileged_groups_of(u)
        if g:
            rows.append([u.sam, u.display_name, _state(u), "; ".join(g), _dt(u.last_logon), _ou(u.dn)])
    return cols, rows


def r_group_members(db, s, user, p):
    name = (p.get("group") or "").strip().lower()
    if len(name) < 2:
        raise ReportError("Give at least 2 characters of the group name.")
    rows = []
    for u in db.scalars(_users(db, s, user).order_by(DirectoryUser.display_name)):
        for g in u.groups or []:
            if name in _cn(g).lower():
                rows.append([_cn(g), u.sam, u.display_name, _state(u), u.department])
    rows.sort(key=lambda r: (r[0].lower(), r[2].lower()))
    return ["Group", "Login", "Display name", "State", "Department"], rows[:MAX_ROWS + 1]


def r_requests(db, s, user, p):
    f, t = _date_param(p, "date_from"), _date_param(p, "date_to")
    status = p.get("status", "")
    stmt = select(ProvisionRequest).where(ProvisionRequest.domain_id == s.id)
    if f:
        stmt = stmt.where(ProvisionRequest.created_at >= f)
    if t:
        stmt = stmt.where(ProvisionRequest.created_at < t + timedelta(days=1))
    if status:
        stmt = stmt.where(ProvisionRequest.status == status)
    reqs = list(db.scalars(stmt.order_by(ProvisionRequest.id.desc()).limit(MAX_ROWS + 1)))
    ids = [r.id for r in reqs]
    who: dict[tuple[int, str], str] = {}
    if ids:
        for d in db.scalars(select(RequestDecision).where(RequestDecision.request_id.in_(ids),
                                                         RequestDecision.superseded_at.is_(None),
                                                         RequestDecision.action.in_(("confirm", "approve")))):
            who[(d.request_id, d.action)] = d.actor_name
    cols = ["Request", "Status", "First name", "Last name", "Login", "UPN", "OU", "Team", "Department", "Requested by",
            "Created", "Confirmed by", "Approved by", "Provisioned by", "Provisioned at", "DN", "GUID"]
    rows = []
    for r in reqs:
        v = next((x for x in r.versions if x.version_no == r.current_version), None)
        rows.append([r.id, r.status, r.first_name, r.last_name, v.sam if v else "", v.upn if v else "",
                     v.ou_dn if v else "", r.team, r.department, r.created_by_name, _dt(r.created_at),
                     who.get((r.id, "confirm"), ""), who.get((r.id, "approve"), ""), r.provisioned_by,
                     _dt(r.provisioned_at), r.ad_dn or "", r.ad_guid or ""])
    return cols, rows


def r_resets(db, s, user, p):
    f, t = _date_param(p, "date_from"), _date_param(p, "date_to")
    stmt = select(PasswordResetLog).where(PasswordResetLog.domain_id == s.id)
    if f:
        stmt = stmt.where(PasswordResetLog.created_at >= f)
    if t:
        stmt = stmt.where(PasswordResetLog.created_at < t + timedelta(days=1))
    cols = ["When", "Requested by", "Scope", "Account", "Delivered to", "Reset", "E-mail delivery"]
    return cols, [[_dt(r.created_at), r.requester_name, r.scope, r.target_sam, r.delivered_to, r.reset_result,
                   r.delivery_result] for r in db.scalars(stmt.order_by(PasswordResetLog.id.desc()).limit(MAX_ROWS + 1))]


def r_sync(db, s, user, p):
    f, t = _date_param(p, "date_from"), _date_param(p, "date_to")
    stmt = select(SyncRun).where(SyncRun.domain_id == s.id)
    if f:
        stmt = stmt.where(SyncRun.started_at >= f)
    if t:
        stmt = stmt.where(SyncRun.started_at < t + timedelta(days=1))
    cols = ["Started", "Finished", "Trigger", "By", "Result", "Users seen", "Added", "Changed", "Removed",
            "Groups seen", "Error"]
    return cols, [[_dt(r.started_at), _dt(r.finished_at), r.trigger, r.started_by, r.status, r.users_seen,
                   r.users_added, r.users_changed, r.users_removed, r.groups_seen, r.error or ""]
                  for r in db.scalars(stmt.order_by(SyncRun.id.desc()).limit(MAX_ROWS + 1))]


def r_supervisors(db, s, user, p):
    stmt = select(SupervisorAssignment, AppUser.username).join(AppUser, AppUser.id == SupervisorAssignment.supervisor_id) \
        .where(SupervisorAssignment.domain_id == s.id, SupervisorAssignment.effective_to.is_(None)) \
        .order_by(AppUser.username, SupervisorAssignment.employee_sam).limit(MAX_ROWS + 1)
    return ["Supervisor", "Employee login", "Employee name", "Since", "Assigned by"], \
        [[sup, a.employee_sam, a.employee_name, _dt(a.effective_from), a.changed_by] for a, sup in db.execute(stmt)]


@dataclass
class Report:
    key: str
    title: str
    description: str
    perm: str
    fn: Callable
    params: list[dict] = field(default_factory=list)
    from_snapshot: bool = False


DATE = [{"name": "date_from", "label": "From", "type": "date"}, {"name": "date_to", "label": "To", "type": "date"}]
REPORTS: dict[str, Report] = {r.key: r for r in [
    Report("users", "Users", "Every account in the synchronised directory.", "sync.view", r_users,
           [{"name": "state", "label": "State", "type": "select", "options": ["", "enabled", "disabled", "locked", "removed"]},
            {"name": "department", "label": "Department contains", "type": "text"}], True),
    Report("stale_accounts", "Stale accounts", "Enabled accounts that have not signed in for a number of days.",
           "sync.view", r_stale, [{"name": "days", "label": "Days without sign-in", "type": "number", "default": 90}], True),
    Report("never_logged_on", "Never signed in", "Enabled accounts older than N days that never signed in.", "sync.view",
           r_never, [{"name": "days", "label": "Older than (days)", "type": "number", "default": 30}], True),
    Report("privileged_accounts", "Privileged accounts", "Members of Domain Admins, Enterprise Admins and other "
           "built-in administrative groups.", "sync.view", r_privileged, [], True),
    Report("group_members", "Group membership", "Members of groups whose name contains the text.", "sync.view",
           r_group_members, [{"name": "group", "label": "Group name contains", "type": "text"}], True),
    Report("provisioning", "Provisioning requests", "Requests with who confirmed, approved and provisioned them.",
           "request.view", r_requests, DATE + [{"name": "status", "label": "Status", "type": "select", "options": [
               "", "pending_soc", "pending_confirmation", "pending_approval", "approved", "rejected", "provisioning",
               "provisioned", "failed"]}]),
    Report("password_resets", "Password resets", "Who reset whom and whether the e-mail was delivered. Never "
           "contains passwords.", "audit.view", r_resets, DATE),
    Report("sync_history", "Sync history", "Directory sync runs and their outcome.", "sync.view", r_sync, DATE),
    Report("supervisor_mappings", "Supervisor mappings", "Current employee to supervisor assignments.",
           "supervisor.manage", r_supervisors),
]}


def run(db: Session, s: AdSettings, user: AppUser, key: str, params: dict) -> dict:
    rep = REPORTS.get(key)
    if not rep:
        raise ReportError("Unknown report.", 404)
    cols, rows = rep.fn(db, s, user, params)
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    return {"key": key, "title": rep.title, "columns": cols, "rows": rows, "truncated": truncated,
            "data_as_of": last_sync(db, s.id) if rep.from_snapshot else None}


# ---------------------------------------------------------------- export
def export(result: dict, fmt: str, domain: str, params: dict) -> tuple[bytes, str, str]:
    cols, rows = result["columns"], [[_safe(c) for c in r] for r in result["rows"]]
    base = f"{result['key']}-{domain}-{datetime.utcnow():%Y%m%d}".replace(" ", "_")
    if fmt == "csv":
        return to_csv(cols, rows), f"{base}.csv", "text/csv"
    if fmt == "xlsx":
        return (to_xlsx(cols, rows, result["title"]), f"{base}.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    if fmt == "pdf":
        return to_pdf(result, domain, params), f"{base}.pdf", "application/pdf"
    raise ReportError("format must be csv, xlsx or pdf.")


def to_pdf(result: dict, domain: str, params: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    st = getSampleStyleSheet()
    cell = st["BodyText"].clone("cell", fontSize=6.5, leading=8)
    head = st["BodyText"].clone("head", fontSize=7, leading=8, textColor=colors.white)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=24,
                            title=result["title"])
    shown = result["rows"][:PDF_MAX_ROWS]
    meta = [f"Domain: {domain}", f"Generated: {datetime.utcnow():%Y-%m-%d %H:%M} UTC", f"Rows: {len(result['rows'])}"]
    if result.get("data_as_of"):
        meta.append(f"Directory data as of last sync: {_dt(result['data_as_of'])} UTC")
    shown_params = {k: v for k, v in params.items() if v}
    if shown_params:
        meta.append("Filters: " + ", ".join(f"{k}={v}" for k, v in shown_params.items()))
    story = [Paragraph(escape(result["title"]), st["Title"]), Paragraph(escape(" · ".join(meta)), st["BodyText"])]
    if len(result["rows"]) > len(shown):
        story.append(Paragraph(f"Only the first {PDF_MAX_ROWS} rows are shown. Export CSV or Excel for all rows.", st["BodyText"]))
    story.append(Spacer(1, 8))
    data = [[Paragraph(escape(str(c)), head) for c in result["columns"]]]
    data += [[Paragraph(escape(str(c)), cell) for c in r] for r in shown]
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#195a54")),
                           ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c9d3d2")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f8f7")])]))
    story.append(t)
    doc.build(story)
    return buf.getvalue()
