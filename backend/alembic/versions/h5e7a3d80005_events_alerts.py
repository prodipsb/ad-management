"""Windows security events and alerts

Revision ID: h5e7a3d80005
Revises: g4d6f2c70004
"""
import sqlalchemy as sa
from alembic import op

revision = "h5e7a3d80005"
down_revision = "g4d6f2c70004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ad_settings", sa.Column("event_collection", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("ad_settings", sa.Column("alert_emails", sa.Text(), nullable=False, server_default=""))
    op.add_column("ad_settings", sa.Column("alert_expected_actors", sa.Text(), nullable=False, server_default=""))
    op.add_column("ad_settings", sa.Column("alert_config", sa.JSON(), nullable=True))
    op.add_column("ad_workers", sa.Column("events_polled_at", sa.DateTime(), nullable=True))
    op.add_column("ad_workers", sa.Column("events_error", sa.String(300), nullable=False, server_default=""))
    op.create_table(
        "security_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_host", sa.String(128), nullable=False),
        sa.Column("record_id", sa.BigInteger(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False, server_default=""),
        sa.Column("target", sa.String(128), nullable=False, server_default=""),
        sa.Column("group_name", sa.String(256), nullable=False, server_default=""),
        sa.Column("member_dn", sa.String(512), nullable=False, server_default=""),
        sa.Column("source_ip", sa.String(64), nullable=False, server_default=""),
        sa.Column("workstation", sa.String(128), nullable=False, server_default=""),
        sa.Column("detail", sa.String(256), nullable=False, server_default=""),
        sa.Column("received_at", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("domain_id", "source_host", "record_id", name="uq_secevents_source_record"),
    )
    op.create_index("ix_security_events_domain_id", "security_events", ["domain_id"])
    op.create_index("ix_security_events_event_id", "security_events", ["event_id"])
    op.create_index("ix_security_events_occurred_at", "security_events", ["occurred_at"])
    op.create_index("ix_security_events_target", "security_events", ["target"])
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rule", sa.String(48), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(256), nullable=False, server_default=""),
        sa.Column("fingerprint", sa.String(300), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("notified_at", sa.DateTime(), nullable=True),
        sa.Column("notify_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("handled_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.Column("note", sa.String(500), nullable=False, server_default=""),
    )
    for c in ("domain_id", "rule", "fingerprint", "status"):
        op.create_index(f"ix_alerts_{c}", "alerts", [c])


def downgrade() -> None:
    op.drop_table("alerts")
    op.drop_table("security_events")
    for c in ("events_error", "events_polled_at"):
        op.drop_column("ad_workers", c)
    for c in ("alert_config", "alert_expected_actors", "alert_emails", "event_collection"):
        op.drop_column("ad_settings", c)
