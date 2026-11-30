"""Link bills and invoices to income and expenditure categories."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261130doccats"
down_revision: Union[str, Sequence[str], None] = "20261130acctcats"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bills", sa.Column("accounting_category_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_bills_accounting_category_id",
        "bills",
        "accounting_categories",
        ["accounting_category_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_bills_org_accounting_category",
        "bills",
        ["org_id", "accounting_category_id"],
    )

    op.add_column("invoices", sa.Column("accounting_category_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_invoices_accounting_category_id",
        "invoices",
        "accounting_categories",
        ["accounting_category_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_invoices_org_accounting_category",
        "invoices",
        ["org_id", "accounting_category_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_invoices_org_accounting_category", table_name="invoices")
    op.drop_constraint("fk_invoices_accounting_category_id", "invoices", type_="foreignkey")
    op.drop_column("invoices", "accounting_category_id")
    op.drop_index("ix_bills_org_accounting_category", table_name="bills")
    op.drop_constraint("fk_bills_accounting_category_id", "bills", type_="foreignkey")
    op.drop_column("bills", "accounting_category_id")
