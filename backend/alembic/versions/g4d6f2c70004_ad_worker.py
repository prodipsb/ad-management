"""PowerShell worker: workers, jobs, per-domain write mode

Revision ID: g4d6f2c70004
Revises: f3c5e1b60003
"""
import sqlalchemy as sa
from alembic import op

revision = "g4d6f2c70004"
down_revision = "f3c5e1b60003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ad_settings", sa.Column("write_mode", sa.String(16), nullable=False, server_default="ldap"))
    op.create_table(
        "ad_workers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_hint", sa.String(8), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("last_seen_ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("version", sa.String(32), nullable=False, server_default=""),
        sa.Column("host", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_ad_workers_domain_id", "ad_workers", ["domain_id"])
    op.create_table(
        "ad_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("op", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("has_secret", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("claimed_by", sa.Integer(), sa.ForeignKey("ad_workers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("claimed_at", sa.DateTime(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_ad_jobs_domain_id", "ad_jobs", ["domain_id"])
    op.create_index("ix_ad_jobs_status", "ad_jobs", ["status"])
    op.create_index("ix_ad_jobs_created_at", "ad_jobs", ["created_at"])


def downgrade() -> None:
    op.drop_table("ad_jobs")
    op.drop_table("ad_workers")
    op.drop_column("ad_settings", "write_mode")
