"""Link bills and invoices to the tenant's tax-code catalogue.

Rates remain snapshots on the document; the tax-code FK records which
organisation-defined rule was selected when the document was entered.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261212taxdoclinks"
down_revision: Union[str, Sequence[str], None] = "20261211taxcodes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("bills", sa.Column("vat_tax_code_id", sa.UUID(), nullable=True))
    op.add_column("bills", sa.Column("wht_tax_code_id", sa.UUID(), nullable=True))
    op.add_column("invoices", sa.Column("vat_tax_code_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_bills_vat_tax_code_id", "bills", "tax_codes",
        ["vat_tax_code_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_bills_wht_tax_code_id", "bills", "tax_codes",
        ["wht_tax_code_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_invoices_vat_tax_code_id", "invoices", "tax_codes",
        ["vat_tax_code_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index("ix_bills_vat_tax_code_id", "bills", ["vat_tax_code_id"])
    op.create_index("ix_bills_wht_tax_code_id", "bills", ["wht_tax_code_id"])
    op.create_index("ix_invoices_vat_tax_code_id", "invoices", ["vat_tax_code_id"])


def downgrade() -> None:
    op.drop_index("ix_invoices_vat_tax_code_id", table_name="invoices")
    op.drop_index("ix_bills_wht_tax_code_id", table_name="bills")
    op.drop_index("ix_bills_vat_tax_code_id", table_name="bills")
    op.drop_constraint("fk_invoices_vat_tax_code_id", "invoices", type_="foreignkey")
    op.drop_constraint("fk_bills_wht_tax_code_id", "bills", type_="foreignkey")
    op.drop_constraint("fk_bills_vat_tax_code_id", "bills", type_="foreignkey")
    op.drop_column("invoices", "vat_tax_code_id")
    op.drop_column("bills", "wht_tax_code_id")
    op.drop_column("bills", "vat_tax_code_id")
