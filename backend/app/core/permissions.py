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
]

ALL_CODES = [p[0] for p in PERMISSIONS]

ADMIN_ROLE = "Admin"

DEFAULT_ROLES: dict[str, tuple[str, list[str]]] = {
    ADMIN_ROLE: ("Full access to everything", ALL_CODES),
    "Supervisor": (
        "Creates and maintains AD users within allowed OUs",
        [
            "ad.user.view",
            "ad.user.namecheck",
            "ad.user.create",
            "ad.user.enable_disable",
            "ad.user.reset_password",
            "ad.user.unlock",
            "ad.import.check",
            "ad.import.create",
        ],
    ),
    "Manager": (
        "Checks names, reviews imports and audit history",
        ["ad.user.view", "ad.user.namecheck", "ad.import.check", "ad.import.view_all", "audit.view"],
    ),
}
