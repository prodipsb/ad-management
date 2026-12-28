"""Bulk import: parse CSV/XLSX, check names (script-compatible), optionally create users."""

import csv
import io
import json
import logging
import re
from datetime import datetime

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import select

from app.core.clock import utcnow
from app.core.config import settings
from app.core.deps import user_ou_scopes, user_permissions
from app.core.redis import get_redis
from app.core.security import decrypt, encrypt, generate_password
from app.db import SessionLocal
from app.models import AppUser, ImportJob, ImportRow, UserTemplate
from app.services import supervision
from app.services.ad import load_ad_settings, open_directory
from app.services.ad.base import DirectoryError
from app.services.ad.naming import RESULT_COLUMNS, NameResolver, NamingRules, row_state
from app.services.audit import audit
from app.services.provisioning import ProvisionInput, plan_user
from app.services.workflow import WorkflowError

log = logging.getLogger(__name__)

REQUIRED = ["FirstName", "LastName", "DisplayName"]
CREATE_COLUMNS = [
    "OU",
    "Email",
    "Department",
    "Title",
    "Office",
    "Phone",
    "Mobile",
    "Company",
    "EmployeeID",
    "Description",
    "Groups",
    "Supervisor",
    "Template",
    "Password",
]
ALIASES = {
    "FirstName": ["firstname", "givenname", "first"],
    "LastName": ["lastname", "surname", "sn", "last"],
    "DisplayName": ["displayname", "fullname"],
    "OU": ["ou", "oudn", "organizationalunit", "path"],
    "Email": ["email", "mail", "emailaddress"],
    "Department": ["department", "dept"],
    "Title": ["title", "jobtitle", "designation"],
    "Office": ["office"],
    "Phone": ["phone", "telephone", "telephonenumber"],
    "Mobile": ["mobile", "mobilephone", "cell"],
    "Company": ["company"],
    "EmployeeID": ["employeeid", "empid", "employeeno", "employeenumber"],
    "Description": ["description"],
    "Groups": ["groups", "group", "memberof"],
    "Template": ["template"],
    "Password": ["password"],
    "Team": ["team"],
    "EmployeeType": ["employeetype", "type", "emptype"],
    "Supervisor": ["supervisor", "supervisorusername", "manager"],
}
WORKFLOW_REQUIRED = ["FirstName", "LastName"]
WORKFLOW_COLUMNS = ["Team", "Department", "EmployeeType", "Supervisor", "OU", "Groups", "DisplayName"]
_ALIAS_LOOKUP = {alias: canon for canon, aliases in ALIASES.items() for alias in aliases}
PASSWORD_KEY = "_password_enc"
PASSWORDS_TTL = 24 * 3600


class ImportFileError(ValueError):
    pass


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header).lower())


def parse_upload(content: bytes, filename: str, required: list[str] | None = None,
                 columns: list[str] | None = None) -> list[dict]:
    if len(content) > settings.max_upload_mb * 1024 * 1024:
        raise ImportFileError(f"File is larger than {settings.max_upload_mb} MB.")
    if not content:
        raise ImportFileError("File is empty.")

    if content[:4] == b"PK\x03\x04":
        try:
            df = pd.read_excel(io.BytesIO(content), dtype=str, engine="openpyxl")
        except Exception as e:
            raise ImportFileError(f"Cannot read Excel file: {e}") from e
    elif content[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ImportFileError("Old .xls format is not supported. Save as .xlsx or .csv.")
    else:
        for enc in ("utf-8-sig", "cp1252"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ImportFileError("File is not a readable CSV (unknown encoding).")
        try:
            df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False, skipinitialspace=True)
        except Exception as e:
            raise ImportFileError(f"Cannot read CSV file: {e}") from e

    df = df.fillna("")
    rename = {}
    for col in df.columns:
        canon = _ALIAS_LOOKUP.get(_norm(col))
        if canon and canon not in rename.values():
            rename[col] = canon
    df = df.rename(columns=rename)
    required = required or REQUIRED
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ImportFileError(f"Missing required column(s): {', '.join(missing)}. Download the template.")

    keep = [c for c in ([*required, *columns] if columns else [*REQUIRED, *CREATE_COLUMNS]) if c in df.columns]
    rows = []
    for rec in df[keep].to_dict(orient="records"):
        rec = {k: str(v).strip() for k, v in rec.items()}
        if not any(rec.values()):
            continue
        pw = rec.pop("Password", "")
        if pw:
            rec[PASSWORD_KEY] = encrypt(pw)
        rows.append(rec)
    if not rows:
        raise ImportFileError("No data rows found.")
    if len(rows) > settings.max_upload_rows:
        raise ImportFileError(f"Too many rows ({len(rows)}); the limit is {settings.max_upload_rows}.")
    return rows


def _input_from_raw(raw: dict, display: str, sam: str, templates: dict, password: str = "") -> ProvisionInput:
    tname = raw.get("Template", "")
    return ProvisionInput(
        first_name=raw.get("FirstName", ""),
        last_name=raw.get("LastName", ""),
        display_name=display,
        sam=sam,
        ou_dn=raw.get("OU", ""),
        template=templates.get(tname.lower()) if tname else None,
        email=raw.get("Email", ""),
        department=raw.get("Department", ""),
        title=raw.get("Title", ""),
        office=raw.get("Office", ""),
        phone=raw.get("Phone", ""),
        mobile=raw.get("Mobile", ""),
        company=raw.get("Company", ""),
        employee_id=raw.get("EmployeeID", ""),
        description=raw.get("Description", ""),
        groups=[g for g in re.split(r"[;|]", raw.get("Groups", "")) if g.strip()],
        password=password,
    )


def validate_job(job_id: int) -> None:
    db = SessionLocal()
    job = None
    try:
        job = db.get(ImportJob, job_id)
        if not job:
            return
        job.status = "validating"
        job.started_at = utcnow()
        job.finished_at = None
        job.processed = job.ok_count = job.warn_count = job.error_count = 0
        job.message = None
        db.commit()

        user = db.get(AppUser, job.uploaded_by) if job.uploaded_by else None
        scopes = user_ou_scopes(user) if user else []
        s = load_ad_settings(db, job.domain_id)
        rules = NamingRules.from_settings(s)
        templates = {t.name.lower(): t for t in db.scalars(select(UserTemplate))}
        rows = db.scalars(select(ImportRow).where(ImportRow.job_id == job_id).order_by(ImportRow.row_no)).all()

        d = open_directory(s)
        try:
            resolver = NameResolver(d, rules)
            seen_mail: dict[str, int] = {}
            seen_emp: dict[str, int] = {}
            for r in rows:
                r.create_status = None
                r.create_message = None
                if r.excluded:
                    r.state, r.result, r.messages = "excluded", {}, ["Excluded from this run."]
                    job.processed += 1
                    continue
                raw = r.raw
                result, messages = resolver.check(raw.get("FirstName", ""), raw.get("LastName", ""), raw.get("DisplayName", ""))
                state = row_state(result)

                if job.mode == "create" and state != "error":
                    tname = raw.get("Template", "")
                    if tname and tname.lower() not in templates:
                        messages.append(f"Template not found: {tname}")
                        state = "error"
                    for key, seen, label in (("Email", seen_mail, "Email"), ("EmployeeID", seen_emp, "EmployeeID")):
                        v = raw.get(key, "").lower()
                        if v:
                            if v in seen:
                                messages.append(f"{label} duplicates row {seen[v]} in this file.")
                                state = "error"
                            else:
                                seen[v] = r.row_no
                    try:
                        supervision.find_eligible(db, job.domain_id, raw.get("Supervisor", ""))
                    except WorkflowError as e:
                        messages.append(e.message)
                        state = "error"
                    inp = _input_from_raw(raw, result["SuggestedDisplayName"], result["SuggestedLogin"], templates)
                    new_user, errors, warnings = plan_user(d, s, inp, scopes, check_names=False)
                    messages += errors + warnings
                    if errors:
                        state = "error"
                    elif warnings and state == "ok":
                        state = "warn"
                    if new_user:
                        result["OU"] = new_user.ou_dn
                        result["UPN"] = new_user.upn
                        result["Groups"] = "; ".join(new_user.group_dns)

                r.result, r.messages, r.state = result, messages, state
                job.processed += 1
                job.ok_count += state == "ok"
                job.warn_count += state == "warn"
                job.error_count += state == "error"
                db.commit()
        finally:
            d.close()
        job.status = "validated"
    except DirectoryError as e:
        db.rollback()
        job = db.get(ImportJob, job_id)
        job.status = "failed"
        job.message = f"The check could not be completed, so nothing was created. {e}"
    except Exception as e:
        log.exception("validate_job %s failed", job_id)
        db.rollback()
        job = db.get(ImportJob, job_id)
        job.status = "failed"
        log.exception("Import job %s failed", job_id)
        job.message = "Something went wrong on the server. Try again, or ask your administrator to check the log."
    finally:
        if job:
            job.finished_at = utcnow()
            db.commit()
        db.close()


def may_create_directly(user: AppUser | None) -> bool:
    """Whether this person may create accounts without the request and approval workflow."""
    return settings.allow_direct_bulk_create or bool(user and "ad.user.create_direct" in user_permissions(user))


def execute_job(job_id: int) -> None:
    db = SessionLocal()
    job = None
    try:
        job = db.get(ImportJob, job_id)
        if not job or job.mode != "create":
            return
        user = db.get(AppUser, job.uploaded_by) if job.uploaded_by else None
        if not may_create_directly(user):  # re-checked here: the permission may have been removed since queuing
            job.status = "failed"
            job.message = "You are not allowed to create accounts directly. Upload the file under Requests."
            db.commit()
            return
        scopes = user_ou_scopes(user) if user else []
        job.status = "executing"
        job.started_at = utcnow()
        job.finished_at = None
        job.created_count = job.failed_count = 0
        db.commit()

        s = load_ad_settings(db, job.domain_id)
        templates = {t.name.lower(): t for t in db.scalars(select(UserTemplate))}
        rows = db.scalars(
            select(ImportRow)
            .where(ImportRow.job_id == job_id, ImportRow.excluded.is_(False), ImportRow.state.in_(["ok", "warn"]))
            .order_by(ImportRow.row_no)
        ).all()
        job.processed = 0
        db.commit()

        passwords: list[dict] = []
        d = open_directory(s)
        try:
            for r in rows:
                if r.create_status == "created":
                    job.processed += 1
                    continue
                raw, res = r.raw, r.result
                given_pw = decrypt(raw.get(PASSWORD_KEY))
                pw = given_pw or generate_password()
                inp = _input_from_raw(raw, res["SuggestedDisplayName"], res["SuggestedLogin"], templates, pw)
                new_user, errors, _ = plan_user(d, s, inp, scopes, check_names=True)
                if errors:
                    r.create_status, r.create_message = "failed", "; ".join(errors)
                    job.failed_count += 1
                else:
                    try:
                        dn = d.create_user(new_user)
                        r.create_status, r.create_message, r.ad_dn = "created", "Created", dn
                        job.created_count += 1
                        if not given_pw:
                            passwords.append(
                                {"DisplayName": new_user.display_name, "Login": new_user.sam, "UPN": new_user.upn, "Password": pw}
                            )
                        audit(user, "ad.user.create", "ad_user", dn, {"sam": new_user.sam, "import_job": job_id}, domain_id=job.domain_id)
                    except DirectoryError as e:
                        r.create_status, r.create_message = "failed", str(e)
                        job.failed_count += 1
                        audit(user, "ad.user.create", "ad_user", new_user.sam, {"import_job": job_id}, "failure", str(e), domain_id=job.domain_id)
                db.commit()  # the account is recorded before the supervisor step, which may roll back
                if r.create_status == "created" and raw.get("Supervisor"):
                    try:
                        account = d.find_by_sam(new_user.sam)
                    except DirectoryError:
                        account = None
                    warning = supervision.link_new_account(
                        db, user, domain_id=job.domain_id, username=raw["Supervisor"], employee_sam=new_user.sam,
                        employee_name=new_user.display_name, employee_guid=account.guid if account else None)
                    if warning:
                        r.create_message = warning
                job.processed += 1
                db.commit()
        finally:
            d.close()
            if passwords:
                get_redis().setex(f"import:{job_id}:passwords", PASSWORDS_TTL, encrypt(json.dumps(passwords)))
                job.has_passwords = True
        job.status = "done"
        audit(user, "ad.import.execute", "import_job", str(job_id),
              {"created": job.created_count, "failed": job.failed_count}, domain_id=job.domain_id)
    except DirectoryError as e:
        db.rollback()
        job = db.get(ImportJob, job_id)
        job.status = "failed"
        job.message = f"Active Directory error: {e}"
    except Exception as e:
        log.exception("execute_job %s failed", job_id)
        db.rollback()
        job = db.get(ImportJob, job_id)
        job.status = "failed"
        log.exception("Import job %s failed", job_id)
        job.message = "Something went wrong on the server. Try again, or ask your administrator to check the log."
    finally:
        if job:
            job.finished_at = utcnow()
            db.commit()
        db.close()


def pop_passwords(job_id: int) -> list[dict] | None:
    """Returns the generated passwords once, then deletes them."""
    r = get_redis()
    key = f"import:{job_id}:passwords"
    value = r.getdel(key)
    return json.loads(decrypt(value)) if value else None


# ---------------------------------------------------------------- exports
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _safe(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s.startswith(_FORMULA_START) else s


def result_table(job: ImportJob, rows: list[ImportRow]) -> tuple[list[str], list[list[str]]]:
    cols = list(RESULT_COLUMNS)
    if job.mode == "create":
        cols += ["OU", "UPN", "Messages", "CreateResult", "CreateMessage", "DistinguishedName"]
    out = []
    for r in rows:
        res = dict(r.result or {})
        for k in ("FirstName", "LastName", "DisplayName"):
            res.setdefault(k, r.raw.get(k, ""))
        if r.excluded:
            res["Status"] = "Excluded"
        line = [res.get(c, "") for c in RESULT_COLUMNS]
        if job.mode == "create":
            line += [
                res.get("OU", ""),
                res.get("UPN", ""),
                " | ".join(r.messages or []),
                r.create_status or "",
                r.create_message or "",
                r.ad_dn or "",
            ]
        out.append([_safe(v) for v in line])
    return cols, out


def to_csv(cols: list[str], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL)
    w.writerow(cols)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def to_xlsx(cols: list[str], rows: list[list[str]], title: str = "Result") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(cols)
    for r in rows:
        ws.append(r)
    for i, c in enumerate(cols, start=1):
        width = max([len(str(c))] + [len(str(r[i - 1])) for r in rows[:500]]) + 2
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(width, 60)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def template_file(mode: str, fmt: str) -> tuple[bytes, str, str]:
    """An empty file with only the column names. `request` is the layout for Requests > Upload."""
    if mode == "request":
        cols, name = list(dict.fromkeys([*WORKFLOW_REQUIRED, *WORKFLOW_COLUMNS])), "ad-request-template"
    else:
        cols = list(REQUIRED) + (["OU", "Groups", "Supervisor"] if mode == "create" else [])
        name = f"ad-import-template-{mode}"
    if fmt == "xlsx":
        return (_empty_xlsx(cols), f"{name}.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return to_csv(cols, []), f"{name}.csv", "text/csv"


def _empty_xlsx(cols: list[str]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Users"
    ws.append(cols)
    ws.freeze_panes = "A2"
    for cell in ws[1]:
        cell.font = Font(bold=True)
        dim = ws.column_dimensions[cell.column_letter]
        dim.width = max(len(cell.value) + 4, 18)
        dim.number_format = "@"  # text, so Excel keeps leading zeros in phone numbers and IDs
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
