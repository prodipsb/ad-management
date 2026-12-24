"""mock directory groups table (no default groups)

Revision ID: j8a9c5f10007
Revises: i6f8b4e90006
"""
import sqlalchemy as sa
from alembic import op

revision = "j8a9c5f10007"
down_revision = "i6f8b4e90006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mock_ad_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("dn", sa.String(512), nullable=False, unique=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.String(1024), nullable=False, server_default=""),
        sa.Column("scope", sa.String(16), nullable=False, server_default="global"),
        sa.Column("category", sa.String(16), nullable=False, server_default="security"),
        sa.Column("when_created", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("mock_ad_groups")
