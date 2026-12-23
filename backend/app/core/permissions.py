"""Permission catalogue. Permissions are defined in code; roles are data managed by Admin."""

PERMISSIONS: list[tuple[str, str, str]] = [
    # code, group, description
    ("ad.user.view", "AD users", "Search and view AD users, OUs and groups"),
    ("ad.user.namecheck", "AD users", "Check display names / logins and get suggestions"),
    ("ad.user.create", "AD users", "Create AD users one at a time"),
    ("ad.user.enable_disable", "AD users", "Enable and disable AD accounts"),
    ("ad.user.reset_password", "AD users", "Reset AD user passwords"),
    ("ad.user.unlock", "AD users", "Unlock locked AD accounts"),
    ("ad.import.check", "Bulk import", "Run bulk name/login checks from CSV/Excel"),
    ("ad.import.create", "Bulk import", "Bulk create AD users from CSV/Excel"),
    ("ad.import.view_all", "Bulk import", "See import jobs uploaded by other people"),
    ("template.manage", "Administration", "Create, edit and delete user templates"),
    ("rbac.user.manage", "Administration", "Manage application users"),
    ("rbac.role.manage", "Administration", "Manage roles, permissions and OU scopes"),
    ("settings.manage", "Administration", "Manage AD connection and naming rules"),
    ("audit.view", "Audit", "View and export the audit log"),
    # Provisioning workflow (each step belongs to a different role)
    ("request.create", "Provisioning workflow", "Upload employee files / create provisioning requests (Production Team)"),
    ("request.view", "Provisioning workflow", "View provisioning requests and their history"),
    ("request.soc_edit", "Provisioning workflow", "Review and edit naming suggestions, add comments (SOC)"),
    ("request.confirm", "Provisioning workflow", "Confirm the final suggestion version (Production Team)"),
    ("request.approve", "Provisioning workflow", "Approve or reject an exact suggestion version (Production Approver)"),
    ("request.provision", "Provisioning workflow", "Provision approved requests in AD (IT Admin)"),
    ("ad.validation.manage", "Administration", "Run the inetOrgPerson validation checklist and release production writes"),
    # Supervisors and password reset
    ("supervisor.manage", "Supervisors", "Assign and reassign employees to supervisors"),
    ("supervisor.view", "Supervisors", "Search supervisor/employee mappings and history"),
    ("password.reset.assigned", "Password reset", "Reset passwords of employees assigned to you"),
    ("password.reset.monitoring", "Password reset", "Reset passwords within your role's OU scope (Monitoring Team)"),
]

ALL_CODES = [p[0] for p in PERMISSIONS]

ADMIN_ROLE = "Admin"

DEFAULT_ROLES: dict[str, tuple[str, list[str]]] = {
    ADMIN_ROLE: ("Full access to everything", ALL_CODES),
    "Supervisor": (
        "Views assigned employees and resets their passwords only",
        ["supervisor.view", "password.reset.assigned"],
    ),
    "IT Admin": (
        "Provisions approved requests and performs authorised AD operations",
        ["ad.user.view", "ad.user.namecheck", "ad.user.enable_disable", "ad.user.unlock", "request.view",
         "request.provision", "supervisor.view", "supervisor.manage"],
    ),
    "SOC": (
        "Reviews and edits naming suggestions",
        ["ad.user.view", "ad.user.namecheck", "request.view", "request.soc_edit"],
    ),
    "Production Team": (
        "Uploads employee files and confirms the final suggestion",
        ["ad.import.check", "request.create", "request.view", "request.confirm"],
    ),
    "Production Approver": (
        "Approves or rejects the exact submitted version",
        ["request.view", "request.approve"],
    ),
    "Monitoring Team": (
        "Scoped monitoring and password resets (restrict with OU scopes)",
        ["ad.user.view", "password.reset.monitoring", "supervisor.view"],
    ),
    "Auditor": (
        "Read-only access to audit and requests",
        ["audit.view", "request.view", "supervisor.view"],
    ),
    "Manager": (
        "Checks names, reviews imports and audit history",
        ["ad.user.view", "ad.user.namecheck", "ad.import.check", "ad.import.view_all", "audit.view"],
    ),
}
