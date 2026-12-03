"""Add controlled reconciliation sessions and audited adjustments."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261204bankrecon"
down_revision: Union[str, Sequence[str], None] = "20261203banksplit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tenant_policy(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {table} "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def _append_only(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER trg_{table}_append_only "
        f"BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION forbid_update_delete()"
    )


def upgrade() -> None:
    op.create_table(
        "bank_reconciliation_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("bank_account_id", sa.UUID(), nullable=False),
        sa.Column("statement_start_date", sa.Date(), nullable=False),
        sa.Column("statement_end_date", sa.Date(), nullable=False),
        sa.Column("opening_balance_minor", sa.BigInteger(), nullable=False),
        sa.Column("closing_balance_minor", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("statement_start_date <= statement_end_date", name="ck_bank_recon_session_dates"),
        sa.CheckConstraint("status IN ('open', 'completed')", name="ck_bank_recon_session_status"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bank_account_id"], ["company_bank_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["completed_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_bank_recon_session_org_account_dates",
        "bank_reconciliation_sessions",
        ["org_id", "bank_account_id", "statement_start_date", "statement_end_date"],
    )
    _tenant_policy("bank_reconciliation_sessions")

    op.create_table(
        "bank_reconciliation_adjustments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("bank_account_id", sa.UUID(), nullable=False),
        sa.Column("journal_entry_id", sa.UUID(), nullable=False),
        sa.Column("statement_date", sa.Date(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("offset_account_code", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount_minor <> 0", name="ck_bank_recon_adjustment_nonzero"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["bank_reconciliation_sessions.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["bank_account_id"], ["company_bank_accounts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["journal_entry_id"], ["journal_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("journal_entry_id", name="uq_bank_recon_adjustment_journal"),
    )
    op.create_index(
        "ix_bank_recon_adjustment_org_session",
        "bank_reconciliation_adjustments",
        ["org_id", "session_id", "statement_date"],
    )
    _tenant_policy("bank_reconciliation_adjustments")
    _append_only("bank_reconciliation_adjustments")

    op.create_table(
        "bank_reconciliation_adjustment_reversals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("adjustment_id", sa.UUID(), nullable=False),
        sa.Column("reversal_journal_entry_id", sa.UUID(), nullable=False),
        sa.Column("reversal_reason", sa.String(length=500), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["adjustment_id"], ["bank_reconciliation_adjustments.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reversal_journal_entry_id"], ["journal_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("adjustment_id", name="uq_bank_recon_adjustment_reversal"),
        sa.UniqueConstraint("reversal_journal_entry_id", name="uq_bank_recon_reversal_journal"),
    )
    _tenant_policy("bank_reconciliation_adjustment_reversals")
    _append_only("bank_reconciliation_adjustment_reversals")


def downgrade() -> None:
    op.drop_table("bank_reconciliation_adjustment_reversals")
    op.drop_table("bank_reconciliation_adjustments")
    op.drop_table("bank_reconciliation_sessions")
