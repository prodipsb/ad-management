"""audit log: domain column

Revision ID: i6f8b4e90006
Revises: h5e7a3d80005
"""
import sqlalchemy as sa
from alembic import op

revision = "i6f8b4e90006"
down_revision = "h5e7a3d80005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable and without a foreign key: older entries have no domain, and history must outlive a domain row.
    op.add_column("audit_logs", sa.Column("domain_id", sa.Integer(), nullable=True))
    op.create_index("ix_audit_logs_domain_id", "audit_logs", ["domain_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_domain_id", table_name="audit_logs")
    op.drop_column("audit_logs", "domain_id")
