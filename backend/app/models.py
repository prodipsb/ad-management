from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

user_roles = Table(
    "user_roles",
    Base.metadata,
    Column("user_id", ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)

role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column("permission_id", ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True),
)

user_domains = Table(
    "user_domains",
    Base.metadata,
    Column("user_id", ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True),
    Column("domain_id", ForeignKey("ad_settings.id", ondelete="CASCADE"), primary_key=True),
)


class AppUser(Base):
    __tablename__ = "app_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str | None] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(255), default="")
    password_hash: Mapped[str | None] = mapped_column(String(255))
    auth_source: Mapped[str] = mapped_column(String(16), default="local")  # local | ad
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    roles: Mapped[list["Role"]] = relationship(secondary=user_roles, lazy="selectin", back_populates="users")
    # Domains this user may work in (users with `domain.manage` implicitly see all of them).
    domains: Mapped[list["AdSettings"]] = relationship(secondary=user_domains, lazy="selectin")


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(String(255), default="")
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    permissions: Mapped[list["Permission"]] = relationship(secondary=role_permissions, lazy="selectin")
    ou_scopes: Mapped[list["RoleOuScope"]] = relationship(
        lazy="selectin", cascade="all, delete-orphan", back_populates="role"
    )
    users: Mapped[list[AppUser]] = relationship(secondary=user_roles, lazy="selectin", back_populates="roles")


class Permission(Base):
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(100), unique=True)
    group_name: Mapped[str] = mapped_column(String(64), default="")
    description: Mapped[str] = mapped_column(String(255), default="")


class RoleOuScope(Base):
    __tablename__ = "role_ou_scopes"

    id: Mapped[int] = mapped_column(primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"), index=True)
    ou_dn: Mapped[str] = mapped_column(String(512))

    role: Mapped[Role] = relationship(back_populates="ou_scopes")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AdSettings(Base):
    __tablename__ = "ad_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    # One row per managed AD domain. Everything else below is that domain's connection/naming configuration.
    name: Mapped[str] = mapped_column(String(64), unique=True, default="default")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    mode: Mapped[str] = mapped_column(String(16), default="mock")  # mock | ldap
    hosts: Mapped[str] = mapped_column(Text, default="")  # comma separated
    port: Mapped[int] = mapped_column(Integer, default=636)
    use_ssl: Mapped[bool] = mapped_column(Boolean, default=True)
    verify_cert: Mapped[bool] = mapped_column(Boolean, default=True)
    base_dn: Mapped[str] = mapped_column(String(512), default="")
    bind_dn: Mapped[str] = mapped_column(String(512), default="")
    bind_password_enc: Mapped[str | None] = mapped_column(Text)
    upn_suffix: Mapped[str] = mapped_column(String(255), default="")
    mail_domain: Mapped[str] = mapped_column(String(255), default="")
    default_ou: Mapped[str] = mapped_column(String(512), default="")
    groups_ou: Mapped[str] = mapped_column(String(512), default="", server_default="")  # only groups below this
    # Naming rules (from users_suggest_script_Version-02.ps1)
    login_prefix: Mapped[str] = mapped_column(String(32), default="genex.")
    username_max_len: Mapped[int] = mapped_column(Integer, default=12)
    username_min_len: Mapped[int] = mapped_column(Integer, default=8)
    enforce_min_len: Mapped[bool] = mapped_column(Boolean, default=False)
    display_separator: Mapped[str] = mapped_column(String(8), default="")
    # Account creation. The existing environment uses New-ADObject -Type inetOrgPerson; production
    # writes stay blocked until an operator has confirmed the validation checklist.
    object_class: Mapped[str] = mapped_column(String(32), default="inetOrgPerson", server_default="inetOrgPerson")
    inetorg_validated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    inetorg_validated_by: Mapped[str] = mapped_column(String(64), default="", server_default="")
    inetorg_validated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Directory synchronisation schedule (history lives in sync_runs)
    sync_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    sync_interval_minutes: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    # Where AD writes run: "ldap" = this backend over LDAPS, "worker" = a Windows PowerShell worker (pull-based)
    write_mode: Mapped[str] = mapped_column(String(16), default="ldap", server_default="ldap")
    # Windows security events (collected by the worker) and the alerts derived from them
    event_collection: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    alert_emails: Mapped[str] = mapped_column(Text, default="")  # comma separated recipients
    alert_expected_actors: Mapped[str] = mapped_column(Text, default="")  # who may create accounts (comma separated)
    alert_config: Mapped[dict | None] = mapped_column(JSON)  # per-rule overrides {rule: {enabled, threshold, window_minutes}}
    display_max_suffix: Mapped[int] = mapped_column(Integer, default=9999)
    login_max_suffix: Mapped[int] = mapped_column(Integer, default=999)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class UserTemplate(Base):
    __tablename__ = "user_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str] = mapped_column(String(255), default="")
    ou_dn: Mapped[str] = mapped_column(String(512), default="")
    groups: Mapped[list] = mapped_column(JSON, default=list)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)  # department, company, title, office, description
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class ImportJob(Base):
    __tablename__ = "import_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="RESTRICT"), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # check | create
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id", ondelete="SET NULL"), index=True)
    uploaded_by_name: Mapped[str] = mapped_column(String(64), default="")
    file_name: Mapped[str] = mapped_column(String(255))
    file_hash: Mapped[str] = mapped_column(String(64))
    # queued | validating | validated | executing | done | failed
    status: Mapped[str] = mapped_column(String(32), default="queued")
    total: Mapped[int] = mapped_column(Integer, default=0)
    processed: Mapped[int] = mapped_column(Integer, default=0)
    ok_count: Mapped[int] = mapped_column(Integer, default=0)
    warn_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    has_passwords: Mapped[bool] = mapped_column(Boolean, default=False)
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportRow(Base):
    __tablename__ = "import_rows"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("import_jobs.id", ondelete="CASCADE"), index=True)
    row_no: Mapped[int] = mapped_column(Integer)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(16), default="pending")  # pending | ok | warn | error
    messages: Mapped[list] = mapped_column(JSON, default=list)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    create_status: Mapped[str | None] = mapped_column(String(16))  # created | failed | skipped
    create_message: Mapped[str | None] = mapped_column(Text)
    ad_dn: Mapped[str | None] = mapped_column(String(512))


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, index=True)
    actor_username: Mapped[str] = mapped_column(String(64), default="")
    actor_ip: Mapped[str] = mapped_column(String(64), default="")
    # No foreign key on purpose: audit history must outlive anything that happens to the domain row.
    domain_id: Mapped[int | None] = mapped_column(Integer, index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    target_type: Mapped[str] = mapped_column(String(32), default="")
    target: Mapped[str] = mapped_column(String(512), default="", index=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[str] = mapped_column(String(16), default="success")
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class MockAdUser(Base):
    """Users of the built-in test directory (AD mode = mock)."""

    __tablename__ = "mock_ad_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    object_guid: Mapped[str] = mapped_column(String(36), unique=True)
    sam: Mapped[str] = mapped_column(String(20), index=True)  # unique per domain (checked in code)
    display_name: Mapped[str] = mapped_column(String(256), index=True)
    cn: Mapped[str] = mapped_column(String(256))
    given_name: Mapped[str] = mapped_column(String(128), default="")
    sn: Mapped[str] = mapped_column(String(128), default="")
    upn: Mapped[str] = mapped_column(String(256), default="")
    mail: Mapped[str] = mapped_column(String(256), default="")
    dn: Mapped[str] = mapped_column(String(512))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    groups: Mapped[list] = mapped_column(JSON, default=list)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    when_created: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_logon: Mapped[datetime | None] = mapped_column(DateTime)


class MockAdGroup(Base):
    """Groups of the built-in test directory. Created by people through the app; none are pre-loaded."""

    __tablename__ = "mock_ad_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    dn: Mapped[str] = mapped_column(String(512), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(1024), default="")
    scope: Mapped[str] = mapped_column(String(16), default="global")
    category: Mapped[str] = mapped_column(String(16), default="security")
    when_created: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# Provisioning workflow: request -> immutable suggestion versions -> decisions bound to a version
# ---------------------------------------------------------------------------
class ProvisionRequest(Base):
    __tablename__ = "provision_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="RESTRICT"), index=True)
    batch_ref: Mapped[str] = mapped_column(String(64), default="", index=True)
    first_name: Mapped[str] = mapped_column(String(128))
    last_name: Mapped[str] = mapped_column(String(128))
    team: Mapped[str] = mapped_column(String(128), default="")
    department: Mapped[str] = mapped_column(String(128), default="")
    employee_type: Mapped[str] = mapped_column(String(64), default="")
    supervisor_username: Mapped[str] = mapped_column(String(64), default="")
    groups: Mapped[list] = mapped_column(JSON, default=list)
    # pending_soc | pending_confirmation | pending_approval | approved | rejected
    # | provisioning | provisioned | failed
    status: Mapped[str] = mapped_column(String(24), default="pending_soc", index=True)
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    approved_version: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_by_name: Mapped[str] = mapped_column(String(64), default="")
    ad_guid: Mapped[str | None] = mapped_column(String(36))
    ad_sid: Mapped[str | None] = mapped_column(String(128))
    ad_dn: Mapped[str | None] = mapped_column(String(512))
    provisioned_version: Mapped[int | None] = mapped_column(Integer)
    provisioned_by: Mapped[str] = mapped_column(String(64), default="")
    provisioned_at: Mapped[datetime | None] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    versions: Mapped[list["SuggestionVersion"]] = relationship(
        order_by="SuggestionVersion.version_no", lazy="selectin", back_populates="request"
    )


class SuggestionVersion(Base):
    """One naming suggestion. Never updated or deleted: every edit is a new row."""

    __tablename__ = "suggestion_versions"
    __table_args__ = (UniqueConstraint("request_id", "version_no", name="uq_suggestion_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("provision_requests.id", ondelete="RESTRICT"), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    display_name: Mapped[str] = mapped_column(String(256))
    sam: Mapped[str] = mapped_column(String(20), index=True)
    upn: Mapped[str] = mapped_column(String(256))
    ou_dn: Mapped[str] = mapped_column(String(512))
    comment: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(Integer)
    created_by_name: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    request: Mapped[ProvisionRequest] = relationship(back_populates="versions")


@event.listens_for(SuggestionVersion, "before_update")
@event.listens_for(SuggestionVersion, "before_delete")
def _suggestion_is_immutable(mapper, connection, target):
    raise ValueError("Suggestion versions are immutable; create a new version instead.")


class RequestDecision(Base):
    """Workflow actions on a request. Approvals/confirmations point at an exact version and can be superseded."""

    __tablename__ = "request_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("provision_requests.id", ondelete="RESTRICT"), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    # submit | confirm | return | approve | reject | edit | provision
    action: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[int | None] = mapped_column(Integer)
    actor_name: Mapped[str] = mapped_column(String(64), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------------------------------------------------------------------
# Supervisors and password resets
# ---------------------------------------------------------------------------
class SupervisorAssignment(Base):
    """Employee -> supervisor mapping with history. The open row (effective_to IS NULL) is the current one."""

    __tablename__ = "supervisor_assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="RESTRICT"), index=True)
    employee_sam: Mapped[str] = mapped_column(String(20), index=True)
    employee_name: Mapped[str] = mapped_column(String(256), default="")
    employee_guid: Mapped[str | None] = mapped_column(String(36))
    supervisor_id: Mapped[int] = mapped_column(ForeignKey("app_users.id", ondelete="RESTRICT"), index=True)
    effective_from: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    effective_to: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    changed_by: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str] = mapped_column(String(255), default="")


class PasswordResetLog(Base):
    """Who reset whom and what happened. Deliberately has no password column."""

    __tablename__ = "password_resets"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="RESTRICT"), index=True)
    requester_id: Mapped[int | None] = mapped_column(Integer, index=True)
    requester_name: Mapped[str] = mapped_column(String(64), default="")
    scope: Mapped[str] = mapped_column(String(16), default="supervisor")  # supervisor | monitoring
    target_sam: Mapped[str] = mapped_column(String(20), index=True)
    target_guid: Mapped[str | None] = mapped_column(String(36))
    delivered_to: Mapped[str] = mapped_column(String(255), default="")
    reset_result: Mapped[str] = mapped_column(String(16), default="pending")  # success | failed
    delivery_result: Mapped[str] = mapped_column(String(16), default="pending")  # sent | failed | skipped
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


# ---------------------------------------------------------------------------
# Directory synchronisation: a read-only snapshot of each domain and the history of how it was built
# ---------------------------------------------------------------------------
class DirectoryUser(Base):
    __tablename__ = "directory_users"
    __table_args__ = (UniqueConstraint("domain_id", "guid", name="uq_dirusers_domain_guid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    guid: Mapped[str] = mapped_column(String(36))
    sam: Mapped[str] = mapped_column(String(64), index=True)
    display_name: Mapped[str] = mapped_column(String(256), default="", index=True)
    dn: Mapped[str] = mapped_column(String(512), default="")
    upn: Mapped[str] = mapped_column(String(256), default="")
    mail: Mapped[str] = mapped_column(String(256), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    department: Mapped[str] = mapped_column(String(256), default="")
    title: Mapped[str] = mapped_column(String(256), default="")
    company: Mapped[str] = mapped_column(String(256), default="")
    employee_id: Mapped[str] = mapped_column(String(64), default="")
    groups: Mapped[list] = mapped_column(JSON, default=list)
    when_created: Mapped[datetime | None] = mapped_column(DateTime)
    last_logon: Mapped[datetime | None] = mapped_column(DateTime)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)  # gone from AD at the last sync


class DirectoryGroup(Base):
    __tablename__ = "directory_groups"
    __table_args__ = (UniqueConstraint("domain_id", "dn", name="uq_dirgroups_domain_dn"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    dn: Mapped[str] = mapped_column(String(512))
    name: Mapped[str] = mapped_column(String(256), default="")
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class SyncRun(Base):
    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual | scheduled
    started_by: Mapped[str] = mapped_column(String(64), default="")
    force: Mapped[bool] = mapped_column(Boolean, default=False)  # skip the mass-removal guard
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued | running | success | failed
    started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    users_seen: Mapped[int] = mapped_column(Integer, default=0)
    users_added: Mapped[int] = mapped_column(Integer, default=0)
    users_changed: Mapped[int] = mapped_column(Integer, default=0)
    users_removed: Mapped[int] = mapped_column(Integer, default=0)
    groups_seen: Mapped[int] = mapped_column(Integer, default=0)
    groups_added: Mapped[int] = mapped_column(Integer, default=0)
    groups_removed: Mapped[int] = mapped_column(Integer, default=0)
    changes: Mapped[list] = mapped_column(JSON, default=list)  # capped list of what changed
    changes_total: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class AdWorker(Base):
    """A Windows worker allowed to claim AD jobs for exactly one domain. Only a hash of its token is stored."""

    __tablename__ = "ad_workers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_hint: Mapped[str] = mapped_column(String(8), default="")  # last chars, to tell tokens apart
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_seen_ip: Mapped[str] = mapped_column(String(64), default="", server_default="")
    version: Mapped[str] = mapped_column(String(32), default="", server_default="")
    events_polled_at: Mapped[datetime | None] = mapped_column(DateTime)  # last time its event collector reported in
    events_error: Mapped[str] = mapped_column(String(300), default="", server_default="")
    host: Mapped[str] = mapped_column(String(128), default="", server_default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AdJob(Base):
    """One AD write handed to a worker. The payload never holds a password (see secret_store)."""

    __tablename__ = "ad_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    op: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    has_secret: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # queued -> claimed -> done | failed ; queued -> expired (nobody picked it up in time)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    claimed_by: Mapped[int | None] = mapped_column(ForeignKey("ad_workers.id", ondelete="SET NULL"))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime)
    result: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class SecurityEvent(Base):
    """A Windows security event reported by a worker. Only an allow-listed set of event ids is ever stored."""

    __tablename__ = "security_events"
    __table_args__ = (UniqueConstraint("domain_id", "source_host", "record_id", name="uq_secevents_source_record"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    source_host: Mapped[str] = mapped_column(String(128))
    record_id: Mapped[int] = mapped_column(BigInteger)
    event_id: Mapped[int] = mapped_column(Integer, index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    actor: Mapped[str] = mapped_column(String(128), default="", server_default="")
    target: Mapped[str] = mapped_column(String(128), default="", server_default="", index=True)
    group_name: Mapped[str] = mapped_column(String(256), default="", server_default="")
    member_dn: Mapped[str] = mapped_column(String(512), default="", server_default="")
    source_ip: Mapped[str] = mapped_column(String(64), default="", server_default="")
    workstation: Mapped[str] = mapped_column(String(128), default="", server_default="")
    detail: Mapped[str] = mapped_column(String(256), default="", server_default="")
    received_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Alert(Base):
    """One condition worth a person's attention. `fingerprint` collapses repeats into a single open alert."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("ad_settings.id", ondelete="CASCADE"), index=True)
    rule: Mapped[str] = mapped_column(String(48), index=True)
    severity: Mapped[str] = mapped_column(String(8))  # high | medium | low
    title: Mapped[str] = mapped_column(String(256))
    detail: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(String(256), default="", server_default="")
    fingerprint: Mapped[str] = mapped_column(String(300), index=True)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open | acknowledged | resolved
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    notify_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    handled_by: Mapped[str] = mapped_column(String(64), default="", server_default="")
    handled_at: Mapped[datetime | None] = mapped_column(DateTime)
    note: Mapped[str] = mapped_column(String(500), default="", server_default="")


class MailSettings(Base):
    """One row, edited under Admin > Mail settings. Without it the SMTP_* environment variables apply."""

    __tablename__ = "mail_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    host: Mapped[str] = mapped_column(String(255), default="")
    port: Mapped[int] = mapped_column(Integer, default=587)
    tls_mode: Mapped[str] = mapped_column(String(16), default="starttls")  # starttls | ssl
    username: Mapped[str] = mapped_column(String(255), default="")
    password_enc: Mapped[str | None] = mapped_column(Text)
    sender: Mapped[str] = mapped_column(String(255), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
