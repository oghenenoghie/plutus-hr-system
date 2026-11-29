"""Add partial vendor bill payments and payment reversals.

Revision ID: 20261129billpayments
Revises: 20261129coa_hierarchy
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261129billpayments"
down_revision: Union[str, Sequence[str], None] = "20261129coa_hierarchy"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TYPE bill_status ADD VALUE IF NOT EXISTS 'partially_paid'")
    op.add_column(
        "bills",
        sa.Column("paid_minor", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.execute(
        "UPDATE bills SET paid_minor = amount_minor + vat_minor - wht_amount_minor "
        "WHERE status = 'paid'"
    )
    op.create_table(
        "bill_payments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("bill_id", sa.UUID(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("cash_account_code", sa.String(length=64), nullable=False),
        sa.Column("journal_entry_id", sa.UUID(), nullable=False),
        sa.Column("reversal_of_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount_minor > 0", name="ck_bill_payment_amount_positive"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bill_id"], ["bills.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reversal_of_id"], ["bill_payments.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bill_payments_bill_date", "bill_payments", ["bill_id", "payment_date"])
    op.create_index(
        "uq_bill_payment_reversal",
        "bill_payments",
        ["reversal_of_id"],
        unique=True,
        postgresql_where=sa.text("reversal_of_id IS NOT NULL"),
    )
    op.execute("ALTER TABLE bill_payments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bill_payments FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bill_payments_tenant_isolation ON bill_payments "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER bill_payments_append_only "
        "BEFORE UPDATE OR DELETE ON bill_payments "
        "FOR EACH ROW EXECUTE FUNCTION forbid_update_delete()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS bill_payments_append_only ON bill_payments")
    op.execute("DROP POLICY IF EXISTS bill_payments_tenant_isolation ON bill_payments")
    op.drop_index("uq_bill_payment_reversal", table_name="bill_payments")
    op.drop_index("ix_bill_payments_bill_date", table_name="bill_payments")
    op.drop_table("bill_payments")
    op.drop_column("bills", "paid_minor")
