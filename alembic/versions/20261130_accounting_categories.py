"""Create tenant-scoped income and expenditure category catalogues."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261130acctcats"
down_revision: Union[str, Sequence[str], None] = "20261130manualjournal"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "accounting_categories",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("category_type", sa.String(length=16), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("chart_account_id", sa.UUID(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("category_type IN ('income', 'expenditure')", name="ck_accounting_category_type"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["chart_account_id"], ["chart_accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "category_type", "code", name="uq_accounting_category_org_type_code"),
        sa.UniqueConstraint("org_id", "category_type", "name", name="uq_accounting_category_org_type_name"),
    )
    op.create_index(
        "ix_accounting_categories_org_type_active",
        "accounting_categories",
        ["org_id", "category_type", "is_active"],
    )
    op.execute("ALTER TABLE accounting_categories ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE accounting_categories FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY accounting_categories_tenant_isolation ON accounting_categories "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_accounting_categories_org_type_active", table_name="accounting_categories")
    op.drop_table("accounting_categories")
