"""Link outgoing bank statement lines to payroll payslips.

Supports one-to-many and many-to-one settlement allocations. Amounts are stored
in minor currency units and allocation rows are immutable.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261205payrollbank"
down_revision: Union[str, Sequence[str], None] = "20261204bankrecon"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payroll_statement_allocations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("statement_line_id", sa.UUID(), nullable=False),
        sa.Column("payslip_id", sa.UUID(), nullable=False),
        sa.Column("allocated_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("allocated_minor > 0", name="ck_payroll_stmt_alloc_positive"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["statement_line_id"], ["bank_statement_lines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["payslip_id"], ["payslips.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("statement_line_id", "payslip_id", name="uq_payroll_stmt_alloc_line_payslip"),
    )
    op.create_index("ix_payroll_stmt_alloc_org_line", "payroll_statement_allocations", ["org_id", "statement_line_id"])
    op.create_index("ix_payroll_stmt_alloc_org_payslip", "payroll_statement_allocations", ["org_id", "payslip_id"])
    op.execute("ALTER TABLE payroll_statement_allocations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE payroll_statement_allocations FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY payroll_statement_allocations_tenant_isolation "
        "ON payroll_statement_allocations "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )
    op.execute(
        "CREATE TRIGGER trg_payroll_statement_allocations_append_only "
        "BEFORE UPDATE OR DELETE ON payroll_statement_allocations "
        "FOR EACH ROW EXECUTE FUNCTION forbid_update_delete()"
    )


def downgrade() -> None:
    op.drop_table("payroll_statement_allocations")
