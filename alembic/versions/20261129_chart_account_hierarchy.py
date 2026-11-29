"""Add hierarchical chart-of-accounts support.

Revision ID: 20261129coa_hierarchy
Revises: 20261127benefitapp
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261129coa_hierarchy"
down_revision: Union[str, Sequence[str], None] = "20261127benefitapp"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "chart_accounts",
        sa.Column("parent_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "chart_accounts",
        sa.Column("level", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "chart_accounts",
        sa.Column("is_posting", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_foreign_key(
        "fk_chart_accounts_parent_id",
        "chart_accounts",
        "chart_accounts",
        ["parent_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_chart_accounts_level_positive", "chart_accounts", "level >= 1"
    )
    op.create_index(
        "ix_chart_accounts_org_parent",
        "chart_accounts",
        ["org_id", "parent_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_chart_accounts_org_parent", table_name="chart_accounts")
    op.drop_constraint("ck_chart_accounts_level_positive", "chart_accounts", type_="check")
    op.drop_constraint("fk_chart_accounts_parent_id", "chart_accounts", type_="foreignkey")
    op.drop_column("chart_accounts", "is_posting")
    op.drop_column("chart_accounts", "level")
    op.drop_column("chart_accounts", "parent_id")
