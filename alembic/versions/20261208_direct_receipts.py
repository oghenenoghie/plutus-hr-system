"""Record income received without an invoice (direct receipts)."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261208directreceipts"
down_revision: Union[str, Sequence[str], None] = "20261207payrollexceptions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "direct_receipts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("income_category_id", sa.UUID(), nullable=False),
        sa.Column("category", sa.String(120), nullable=False),
        sa.Column("revenue_account_id", sa.UUID(), nullable=False),
        sa.Column("revenue_account_code", sa.String(64), nullable=False),
        sa.Column("bank_account_id", sa.UUID(), nullable=True),
        sa.Column("payment_account_code", sa.String(64), nullable=False),
        sa.Column("payment_method", sa.String(16), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("payer", sa.String(255), nullable=True),
        sa.Column("reference", sa.String(100), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("vat_minor", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("receipt_date", sa.Date(), nullable=False),
        sa.Column("journal_entry_id", sa.UUID(), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by", sa.UUID(), nullable=True),
        sa.Column("cancellation_reason", sa.String(500), nullable=True),
        sa.Column("reversal_journal_entry_id", sa.UUID(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["income_category_id"], ["accounting_categories.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["revenue_account_id"], ["chart_accounts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["bank_account_id"], ["company_bank_accounts.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["journal_entry_id"], ["journal_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["reversal_journal_entry_id"], ["journal_entries.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["cancelled_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("amount_minor > 0", name="ck_direct_receipt_amount_positive"),
        sa.CheckConstraint("vat_minor >= 0", name="ck_direct_receipt_vat_not_negative"),
        sa.CheckConstraint("total_minor = amount_minor + vat_minor", name="ck_direct_receipt_total"),
        sa.CheckConstraint("payment_method IN ('cash', 'bank')", name="ck_direct_receipt_method"),
        sa.CheckConstraint(
            "(payment_method = 'cash' AND bank_account_id IS NULL) OR "
            "(payment_method = 'bank' AND bank_account_id IS NOT NULL)",
            name="ck_direct_receipt_payment_account",
        ),
        sa.CheckConstraint(
            "(cancelled_at IS NULL AND reversal_journal_entry_id IS NULL) OR "
            "(cancelled_at IS NOT NULL AND reversal_journal_entry_id IS NOT NULL "
            "AND cancellation_reason IS NOT NULL)",
            name="ck_direct_receipt_cancellation",
        ),
    )
    op.create_index("ix_direct_receipts_org_date", "direct_receipts", ["org_id", "receipt_date"])
    op.execute("ALTER TABLE direct_receipts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE direct_receipts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY direct_receipts_tenant_isolation ON direct_receipts "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_direct_receipts_org_date", table_name="direct_receipts")
    op.drop_table("direct_receipts")
