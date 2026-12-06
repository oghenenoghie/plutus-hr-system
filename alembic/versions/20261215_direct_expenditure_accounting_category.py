"""Link direct expenditures to the accounting category catalogue.

Revision ID: 20261215directcat
Revises: 20261214vendbilluniq
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "20261215directcat"
down_revision: Union[str, Sequence[str], None] = "20261214vendbilluniq"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "direct_expenditures",
        sa.Column("accounting_category_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_direct_expenditures_accounting_category_id",
        "direct_expenditures",
        "accounting_categories",
        ["accounting_category_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_direct_expenditures_accounting_category_id",
        "direct_expenditures",
        type_="foreignkey",
    )
    op.drop_column("direct_expenditures", "accounting_category_id")
