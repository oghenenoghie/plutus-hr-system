"""Support one-to-many bank statement matching allocations."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261203bankalloc"
down_revision: Union[str, Sequence[str], None] = "20261202directexp"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bank_statement_allocations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("statement_line_id", sa.UUID(), nullable=False),
        sa.Column("ledger_entry_id", sa.UUID(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["statement_line_id"], ["bank_statement_lines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ledger_entry_id"], ["ledger_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ledger_entry_id", name="uq_bank_statement_allocation_ledger_entry"),
        sa.UniqueConstraint("statement_line_id", "ledger_entry_id", name="uq_bank_statement_allocation_line_entry"),
        sa.CheckConstraint("amount_minor <> 0", name="ck_bank_statement_allocation_nonzero"),
    )
    op.create_index(
        "ix_bank_statement_allocations_org_line",
        "bank_statement_allocations",
        ["org_id", "statement_line_id"],
    )
    op.execute("ALTER TABLE bank_statement_allocations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bank_statement_allocations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bank_statement_allocations_tenant_isolation ON bank_statement_allocations "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )
    # Preserve existing one-to-one matches as one-allocation matches.
    op.execute(
        "INSERT INTO bank_statement_allocations "
        "(id, org_id, statement_line_id, ledger_entry_id, amount_minor, created_at) "
        "SELECT gen_random_uuid(), bsl.org_id, bsl.id, bsl.matched_ledger_entry_id, "
        "le.debit_minor - le.credit_minor, now() "
        "FROM bank_statement_lines bsl "
        "JOIN ledger_entries le ON le.id = bsl.matched_ledger_entry_id "
        "WHERE bsl.matched_ledger_entry_id IS NOT NULL "
        "ON CONFLICT (ledger_entry_id) DO NOTHING"
    )


def downgrade() -> None:
    op.drop_index("ix_bank_statement_allocations_org_line", table_name="bank_statement_allocations")
    op.drop_table("bank_statement_allocations")
