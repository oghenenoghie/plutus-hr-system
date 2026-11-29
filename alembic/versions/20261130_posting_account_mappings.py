"""Add tenant-scoped posting account mappings.

Revision ID: 20261130postingmaps
Revises: 20261129billpayments
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261130postingmaps"
down_revision: Union[str, Sequence[str], None] = "20261129billpayments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "posting_account_mappings",
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("chart_account_id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["chart_account_id"], ["chart_accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("org_id", "role"),
    )
    op.create_index(
        "ix_posting_account_mappings_chart_account",
        "posting_account_mappings",
        ["org_id", "chart_account_id"],
    )
    op.execute("ALTER TABLE posting_account_mappings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE posting_account_mappings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY posting_account_mappings_tenant_isolation ON posting_account_mappings "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_posting_account_mappings_chart_account", table_name="posting_account_mappings")
    op.drop_table("posting_account_mappings")
