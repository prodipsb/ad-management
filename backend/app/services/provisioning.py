"""Turns a request (single form or import row) into a NewUser after checking everything AD-side."""

from dataclasses import dataclass, field

from app.models import AdSettings, UserTemplate
from app.services.ad.base import Directory, NewUser, dn_in_scope
from app.services.ad.naming import ENTERPRISE_PREFIX


@dataclass
class ProvisionInput:
    first_name: str
    last_name: str
    display_name: str
    sam: str
    ou_dn: str = ""
    template: UserTemplate | None = None
    email: str = ""
    department: str = ""
    title: str = ""
    office: str = ""
    phone: str = ""
    mobile: str = ""
    company: str = ""
    employee_id: str = ""
    description: str = ""
    groups: list[str] = field(default_factory=list)
    password: str = ""
    must_change_password: bool | None = None


def plan_user(
    d: Directory,
    s: AdSettings,
    inp: ProvisionInput,
    scopes: list[str] | None,
    check_names: bool = True,
) -> tuple[NewUser | None, list[str], list[str]]:
    """Returns (user, errors, warnings). `user` is None when there are errors."""
    errors: list[str] = []
    warnings: list[str] = []
    t = inp.template
    tattrs = (t.attributes if t else None) or {}

    def pick(value: str, key: str) -> str:
        return (value or "").strip() or str(tattrs.get(key, "") or "").strip()

    ou = (inp.ou_dn or "").strip() or (t.ou_dn if t else "") or s.default_ou
    ou_problem = ""
    if ou and "=" not in ou:  # a short name such as "Agents": accept it when it names exactly one OU
        matches = [o["dn"] for o in d.list_ous() if o["name"].lower() == ou.lower()]
        if len(matches) == 1:
            ou = matches[0]
        elif matches:
            ou_problem = f"Several OUs are called '{ou}'. Enter the full path of the one you want: " + " | ".join(matches)
        else:
            ou_problem = f"There is no OU called '{ou}'. Enter the OU name or its full path (OU=...,DC=...)."
    if ou_problem:
        errors.append(ou_problem)
    elif not ou:
        errors.append("No OU given. Fill the OU column, or set 'Default OU for new users' in AD settings.")
    elif not dn_in_scope(ou, scopes):
        errors.append(f"OU is outside your allowed scope: {ou}")
    elif not d.ou_exists(ou):
        errors.append(f"OU does not exist: {ou}")

    display = inp.display_name.strip()
    sam = inp.sam.strip()
    if len(sam) > 20:
        errors.append(f"Username '{sam}' is longer than 20 characters (AD limit).")
    if not sam:
        errors.append("Username is empty.")
    elif s.login_prefix and not sam.lower().startswith(
            (s.login_prefix.lower(), (ENTERPRISE_PREFIX + s.login_prefix).lower())):
        warnings.append(f"Username does not start with '{s.login_prefix}'.")

    if check_names:
        if display and d.attr_exists("displayName", display):
            errors.append(f"Display name '{display}' already exists in AD (re-run the check).")
        if sam and d.attr_exists("sAMAccountName", sam):
            errors.append(f"Username '{sam}' already exists in AD (re-run the check).")

    if ou and not errors and d.cn_exists(ou, display):
        errors.append(f"An object named '{display}' already exists in {ou}.")

    upn = f"{sam}@{s.upn_suffix}" if s.upn_suffix else sam
    if sam and d.attr_exists("userPrincipalName", upn):
        errors.append(f"UPN '{upn}' already exists.")

    mail = (inp.email or "").strip() or (f"{sam}@{s.mail_domain}" if sam and s.mail_domain else "")
    if mail and d.attr_exists("mail", mail):
        errors.append(f"Email '{mail}' already exists.")

    employee_id = (inp.employee_id or "").strip()
    if employee_id and d.attr_exists("employeeID", employee_id):
        errors.append(f"Employee ID '{employee_id}' already belongs to another AD user (same person?).")

    group_names = list(dict.fromkeys([*(t.groups if t else []), *[g.strip() for g in inp.groups if g.strip()]]))
    group_dns: list[str] = []
    for g in group_names:
        dn = d.resolve_group(g)
        if dn:
            group_dns.append(dn)
        else:
            errors.append(f"Group not found (or outside the allowed Groups OU): {g}")

    if errors:
        return None, errors, warnings

    must_change = inp.must_change_password
    if must_change is None:
        must_change = t.must_change_password if t else True

    return (
        NewUser(
            ou_dn=ou,
            cn=display,
            sam=sam,
            upn=upn,
            display_name=display,
            given_name=inp.first_name.strip(),
            sn=inp.last_name.strip(),
            password=inp.password,
            must_change_password=must_change,
            mail=mail,
            department=pick(inp.department, "department"),
            title=pick(inp.title, "title"),
            office=pick(inp.office, "office"),
            phone=(inp.phone or "").strip(),
            mobile=(inp.mobile or "").strip(),
            company=pick(inp.company, "company"),
            employee_id=employee_id,
            description=pick(inp.description, "description"),
            group_dns=group_dns,
        ),
        [],
        warnings,
    )
