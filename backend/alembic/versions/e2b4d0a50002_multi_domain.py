"""multi-domain: ad_settings rows become domains; requests, imports, supervisors, resets belong to a domain

Revision ID: e2b4d0a50002
Revises: d1a7c0de0001
"""
import sqlalchemy as sa
from alembic import op

revision = "e2b4d0a50002"
down_revision = "d1a7c0de0001"
branch_labels = None
depends_on = None

OWNED = ["provision_requests", "import_jobs", "supervisor_assignments", "password_resets"]


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column("ad_settings", sa.Column("name", sa.String(64), nullable=True))
    op.add_column("ad_settings", sa.Column("is_default", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("ad_settings", sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"))
    bind.execute(sa.text("UPDATE ad_settings SET name = CONCAT('domain-', id)"))
    bind.execute(sa.text("UPDATE ad_settings SET name = 'Default', is_default = 1 "
                         "WHERE id = (SELECT m FROM (SELECT MIN(id) AS m FROM ad_settings) t)"))
    op.alter_column("ad_settings", "name", existing_type=sa.String(64), nullable=False)
    op.create_unique_constraint("uq_ad_settings_name", "ad_settings", ["name"])

    op.create_table(
        "user_domains",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("domain_id", sa.Integer(), sa.ForeignKey("ad_settings.id", ondelete="CASCADE"), primary_key=True),
    )
    # Existing users keep working: they get every domain that exists today (i.e. the one).
    bind.execute(sa.text("INSERT INTO user_domains (user_id, domain_id) SELECT u.id, d.id FROM app_users u, ad_settings d"))

    for table in OWNED:
        op.add_column(table, sa.Column("domain_id", sa.Integer(), nullable=True))
        bind.execute(sa.text(f"UPDATE {table} SET domain_id = (SELECT id FROM ad_settings WHERE is_default = 1)"))
        op.alter_column(table, "domain_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(f"fk_{table}_domain", table, "ad_settings", ["domain_id"], ["id"], ondelete="RESTRICT")
        op.create_index(f"ix_{table}_domain_id", table, ["domain_id"])

    # The built-in test directory can now hold several domains: a login name is unique per domain only.
    op.drop_constraint("sam", "mock_ad_users", type_="unique")
    op.create_index("ix_mock_ad_users_sam", "mock_ad_users", ["sam"])


def downgrade() -> None:
    op.drop_index("ix_mock_ad_users_sam", "mock_ad_users")
    op.create_unique_constraint("sam", "mock_ad_users", ["sam"])
    for table in OWNED:
        # MariaDB will not drop an index that a foreign key still needs: constraint first, then index, then column.
        op.drop_constraint(f"fk_{table}_domain", table, type_="foreignkey")
        op.drop_index(f"ix_{table}_domain_id", table)
        op.drop_column(table, "domain_id")
    op.drop_table("user_domains")
    op.drop_constraint("uq_ad_settings_name", "ad_settings", type_="unique")
    for c in ("is_active", "is_default", "name"):
        op.drop_column("ad_settings", c)
