"""Add split allocations for bank statement reconciliation.

Legacy one-to-one matches are copied into the allocation table before the
new workflow is enabled, preserving existing reconciled records.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261203banksplit"
down_revision: Union[str, Sequence[str], None] = "20261202directexp"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bank_statement_line_allocations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("statement_line_id", sa.UUID(), nullable=False),
        sa.Column("ledger_entry_id", sa.UUID(), nullable=False),
        sa.Column("allocated_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("allocated_minor <> 0", name="ck_bank_stmt_alloc_nonzero"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["statement_line_id"], ["bank_statement_lines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ledger_entry_id"], ["ledger_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ledger_entry_id", name="uq_bank_stmt_alloc_ledger_entry"),
    )
    op.execute("""
        INSERT INTO bank_statement_line_allocations
            (id, org_id, statement_line_id, ledger_entry_id, allocated_minor, created_at)
        SELECT gen_random_uuid(), line.org_id, line.id, entry.id,
               entry.debit_minor - entry.credit_minor, COALESCE(line.created_at, now())
        FROM bank_statement_lines AS line
        JOIN ledger_entries AS entry ON entry.id = line.matched_ledger_entry_id
    """)
    op.create_index(
        "ix_bank_stmt_alloc_org_line",
        "bank_statement_line_allocations",
        ["org_id", "statement_line_id"],
    )
    op.create_index(
        "ix_bank_stmt_alloc_org_ledger",
        "bank_statement_line_allocations",
        ["org_id", "ledger_entry_id"],
    )
    op.execute("ALTER TABLE bank_statement_line_allocations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bank_statement_line_allocations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bank_statement_line_allocations_tenant_isolation "
        "ON bank_statement_line_allocations "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_table("bank_statement_line_allocations")
