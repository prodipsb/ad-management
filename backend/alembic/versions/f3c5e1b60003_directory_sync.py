"""directory sync: snapshot tables, run history, per-domain schedule

Revision ID: f3c5e1b60003
Revises: e2b4d0a50002
"""
import sqlalchemy as sa
from alembic import op

revision = "f3c5e1b60003"
down_revision = "e2b4d0a50002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ad_settings", sa.Column("sync_enabled", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("ad_settings", sa.Column("sync_interval_minutes", sa.Integer(), nullable=False, server_default="60"))

    op.create_table(
        "directory_users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("guid", sa.String(36), nullable=False),
        sa.Column("sam", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(256), nullable=False, server_default=""),
        sa.Column("dn", sa.String(512), nullable=False, server_default=""),
        sa.Column("upn", sa.String(256), nullable=False, server_default=""),
        sa.Column("mail", sa.String(256), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("department", sa.String(256), nullable=False, server_default=""),
        sa.Column("title", sa.String(256), nullable=False, server_default=""),
        sa.Column("company", sa.String(256), nullable=False, server_default=""),
        sa.Column("employee_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("groups", sa.JSON(), nullable=False),
        sa.Column("when_created", sa.DateTime(), nullable=True),
        sa.Column("last_logon", sa.DateTime(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("domain_id", "guid", name="uq_dirusers_domain_guid"),
    )
    op.create_index("ix_directory_users_domain_id", "directory_users", ["domain_id"])
    op.create_index("ix_directory_users_sam", "directory_users", ["sam"])
    op.create_index("ix_directory_users_display_name", "directory_users", ["display_name"])
    op.create_index("ix_directory_users_deleted_at", "directory_users", ["deleted_at"])

    op.create_table(
        "directory_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dn", sa.String(512), nullable=False),
        sa.Column("name", sa.String(256), nullable=False, server_default=""),
        sa.Column("last_seen_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("domain_id", "dn", name="uq_dirgroups_domain_dn"),
    )
    op.create_index("ix_directory_groups_domain_id", "directory_groups", ["domain_id"])

    op.create_table(
        "sync_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"),
        sa.Column("started_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("force", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("started_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        *[sa.Column(c, sa.Integer(), nullable=False, server_default="0") for c in
          ("users_seen", "users_added", "users_changed", "users_removed", "groups_seen", "groups_added",
           "groups_removed", "changes_total")],
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_sync_runs_domain_id", "sync_runs", ["domain_id"])
    op.create_index("ix_sync_runs_started_at", "sync_runs", ["started_at"])


def downgrade() -> None:
    op.drop_table("sync_runs")
    op.drop_table("directory_groups")
    op.drop_table("directory_users")
    op.drop_column("ad_settings", "sync_interval_minutes")
    op.drop_column("ad_settings", "sync_enabled")
