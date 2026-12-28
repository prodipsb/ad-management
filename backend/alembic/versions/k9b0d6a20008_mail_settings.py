"""SMTP settings editable in the app

Revision ID: k9b0d6a20008
Revises: j8a9c5f10007
"""
import sqlalchemy as sa
from alembic import op

revision = "k9b0d6a20008"
down_revision = "j8a9c5f10007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mail_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("host", sa.String(255), nullable=False, server_default=""),
        sa.Column("port", sa.Integer(), nullable=False, server_default="587"),
        sa.Column("tls_mode", sa.String(16), nullable=False, server_default="starttls"),
        sa.Column("username", sa.String(255), nullable=False, server_default=""),
        sa.Column("password_enc", sa.Text()),
        sa.Column("sender", sa.String(255), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("mail_settings")
