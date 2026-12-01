"""Add controlled bank reconciliation sessions.

Revision ID: 20261204bankrecon
Revises: 20261203banksplit
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261204bankrecon"
down_revision: Union[str, Sequence[str], None] = "20261203banksplit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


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
    op.execute("ALTER TABLE bank_reconciliation_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bank_reconciliation_sessions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bank_reconciliation_sessions_tenant_isolation "
        "ON bank_reconciliation_sessions "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_table("bank_reconciliation_sessions")
