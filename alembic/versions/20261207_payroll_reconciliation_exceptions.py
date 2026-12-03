"""Track payroll bank reconciliation exceptions and resolutions."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261207payrollexceptions"
down_revision: Union[str, Sequence[str], None] = "20261206payrollflag"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payroll_reconciliation_exceptions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("bank_account_id", sa.UUID(), nullable=False),
        sa.Column("statement_line_id", sa.UUID(), nullable=False),
        sa.Column("exception_type", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("resolution_note", sa.String(length=1000), nullable=True),
        sa.Column("resolved_by", sa.UUID(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bank_account_id"], ["company_bank_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["statement_line_id"], ["bank_statement_lines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resolved_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "statement_line_id", "exception_type", name="uq_payroll_recon_exception_line_type"),
    )
    op.execute("ALTER TABLE payroll_reconciliation_exceptions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE payroll_reconciliation_exceptions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY payroll_reconciliation_exceptions_tenant_isolation "
        "ON payroll_reconciliation_exceptions USING "
        "(org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_table("payroll_reconciliation_exceptions")
