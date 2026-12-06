"""Scope vendor bill-number uniqueness to each supplier."""

from typing import Sequence, Union

from alembic import op


revision: str = "20261214vendbilluniq"
down_revision: Union[str, Sequence[str], None] = "20261213deptpost"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Supplier invoice numbers are unique within a vendor, not across every
    # vendor in an organisation. Existing rows remain valid because the old
    # organisation-wide constraint was stricter than the new one.
    op.drop_constraint("uq_bill_org_number", "bills", type_="unique")
    op.create_unique_constraint(
        "uq_bill_org_vendor_number",
        "bills",
        ["org_id", "vendor_id", "bill_number"],
    )


def downgrade() -> None:
    # A downgrade can only restore the former constraint if no two vendors
    # in an organisation now share a bill number.
    op.drop_constraint("uq_bill_org_vendor_number", "bills", type_="unique")
    op.create_unique_constraint(
        "uq_bill_org_number",
        "bills",
        ["org_id", "bill_number"],
    )
