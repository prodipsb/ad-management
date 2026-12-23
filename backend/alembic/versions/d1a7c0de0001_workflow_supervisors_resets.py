"""provisioning workflow, supervisor mapping, password reset log, inetOrgPerson gate

Revision ID: d1a7c0de0001
Revises: c36e29802c4a
"""
import sqlalchemy as sa
from alembic import op

revision = "d1a7c0de0001"
down_revision = "c36e29802c4a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ad_settings", sa.Column("object_class", sa.String(32), nullable=False, server_default="inetOrgPerson"))
    op.add_column("ad_settings", sa.Column("inetorg_validated", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("ad_settings", sa.Column("inetorg_validated_by", sa.String(64), nullable=False, server_default=""))
    op.add_column("ad_settings", sa.Column("inetorg_validated_at", sa.DateTime(), nullable=True))

    op.create_table(
        "provision_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("batch_ref", sa.String(64), nullable=False, server_default=""),
        sa.Column("first_name", sa.String(128), nullable=False),
        sa.Column("last_name", sa.String(128), nullable=False),
        sa.Column("team", sa.String(128), nullable=False, server_default=""),
        sa.Column("department", sa.String(128), nullable=False, server_default=""),
        sa.Column("employee_type", sa.String(64), nullable=False, server_default=""),
        sa.Column("supervisor_username", sa.String(64), nullable=False, server_default=""),
        sa.Column("groups", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending_soc"),
        sa.Column("current_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("approved_version", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_by_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("ad_guid", sa.String(36), nullable=True),
        sa.Column("ad_sid", sa.String(128), nullable=True),
        sa.Column("ad_dn", sa.String(512), nullable=True),
        sa.Column("provisioned_version", sa.Integer(), nullable=True),
        sa.Column("provisioned_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("provisioned_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("ix_provision_requests_status", "provision_requests", ["status"])
    op.create_index("ix_provision_requests_batch_ref", "provision_requests", ["batch_ref"])

    op.create_table(
        "suggestion_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("request_id", sa.Integer(), sa.ForeignKey("provision_requests.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("display_name", sa.String(256), nullable=False),
        sa.Column("sam", sa.String(20), nullable=False),
        sa.Column("upn", sa.String(256), nullable=False),
        sa.Column("ou_dn", sa.String(512), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_by_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("request_id", "version_no", name="uq_suggestion_version"),
    )
    op.create_index("ix_suggestion_versions_request_id", "suggestion_versions", ["request_id"])
    op.create_index("ix_suggestion_versions_sam", "suggestion_versions", ["sam"])
    # Defence in depth: the database itself refuses to change or delete a version.
    op.execute("""CREATE TRIGGER suggestion_versions_no_update BEFORE UPDATE ON suggestion_versions
                  FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'suggestion_versions are immutable'""")
    op.execute("""CREATE TRIGGER suggestion_versions_no_delete BEFORE DELETE ON suggestion_versions
                  FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'suggestion_versions are immutable'""")

    op.create_table(
        "request_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("request_id", sa.Integer(), sa.ForeignKey("provision_requests.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("actor_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("superseded_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("ix_request_decisions_request_id", "request_decisions", ["request_id"])

    op.create_table(
        "supervisor_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("employee_sam", sa.String(20), nullable=False),
        sa.Column("employee_name", sa.String(256), nullable=False, server_default=""),
        sa.Column("employee_guid", sa.String(36), nullable=True),
        sa.Column("supervisor_id", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("effective_from", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("effective_to", sa.DateTime(), nullable=True),
        sa.Column("changed_by", sa.String(64), nullable=False, server_default=""),
        sa.Column("note", sa.String(255), nullable=False, server_default=""),
    )
    op.create_index("ix_supervisor_assignments_employee_sam", "supervisor_assignments", ["employee_sam"])
    op.create_index("ix_supervisor_assignments_supervisor_id", "supervisor_assignments", ["supervisor_id"])
    op.create_index("ix_supervisor_assignments_effective_to", "supervisor_assignments", ["effective_to"])

    op.create_table(
        "password_resets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("requester_id", sa.Integer(), nullable=True),
        sa.Column("requester_name", sa.String(64), nullable=False, server_default=""),
        sa.Column("scope", sa.String(16), nullable=False, server_default="supervisor"),
        sa.Column("target_sam", sa.String(20), nullable=False),
        sa.Column("target_guid", sa.String(36), nullable=True),
        sa.Column("delivered_to", sa.String(255), nullable=False, server_default=""),
        sa.Column("reset_result", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("delivery_result", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("ix_password_resets_requester_id", "password_resets", ["requester_id"])
    op.create_index("ix_password_resets_target_sam", "password_resets", ["target_sam"])
    op.create_index("ix_password_resets_created_at", "password_resets", ["created_at"])


def downgrade() -> None:
    for t in ("password_resets", "supervisor_assignments", "request_decisions"):
        op.drop_table(t)
    op.execute("DROP TRIGGER IF EXISTS suggestion_versions_no_update")
    op.execute("DROP TRIGGER IF EXISTS suggestion_versions_no_delete")
    op.drop_table("suggestion_versions")
    op.drop_table("provision_requests")
    for c in ("inetorg_validated_at", "inetorg_validated_by", "inetorg_validated", "object_class"):
        op.drop_column("ad_settings", c)
