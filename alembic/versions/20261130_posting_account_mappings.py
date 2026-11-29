"""Add tenant-scoped posting account mappings.

Revision ID: 20261130postingmaps
Revises: 20261129billpayments
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261130postingmaps"
down_revision: Union[str, Sequence[str], None] = "20261129billpayments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "posting_account_mappings",
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("chart_account_id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["chart_account_id"], ["chart_accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("org_id", "role"),
    )
    defaults = {
        "CASH_DEFAULT": "cash",
        "ACCOUNTS_PAYABLE": "accounts_payable",
        "ACCOUNTS_RECEIVABLE": "accounts_receivable",
        "VAT_INPUT": "vat_receivable",
        "VAT_OUTPUT": "vat_payable",
        "WHT_PAYABLE": "wht_payable",
        "PAYROLL_GROSS_EXPENSE": "payroll_expense_gross",
        "EMPLOYER_PENSION_EXPENSE": "payroll_expense_employer_pension",
        "NSITF_EXPENSE": "payroll_expense_nsitf",
        "ITF_EXPENSE": "payroll_expense_itf",
        "PAYE_PAYABLE": "paye_payable",
        "PENSION_PAYABLE": "pension_payable",
        "NHF_PAYABLE": "nhf_payable",
        "NSITF_PAYABLE": "nsitf_payable",
        "ITF_PAYABLE": "itf_payable",
        "NET_PAY_PAYABLE": "net_pay_payable",
        "UNION_DUES_PAYABLE": "union_dues_payable",
        "BENEFIT_RECOVERY": "benefit_deductions_recovered",
        "EMPLOYEE_LOAN_RECEIVABLE": "employee_loan_receivable",
        "CONTRACTOR_EXPENSE": "contractor_expense",
        "FIXED_ASSETS": "fixed_assets",
        "ACCUMULATED_DEPRECIATION": "accumulated_depreciation",
        "DEPRECIATION_EXPENSE": "depreciation_expense",
        "DISPOSAL_GAIN_LOSS": "disposal_gain_loss",
        "REVALUATION_SURPLUS": "revaluation_surplus",
        "REVALUATION_LOSS": "revaluation_loss",
    }
    for role, code in defaults.items():
        op.execute(sa.text(
            "INSERT INTO posting_account_mappings (org_id, role, chart_account_id) "
            "SELECT org_id, :role, id FROM chart_accounts WHERE code = :code "
            "ON CONFLICT (org_id, role) DO NOTHING"
        ).bindparams(role=role, code=code))
    op.create_index(
        "ix_posting_account_mappings_chart_account",
        "posting_account_mappings",
        ["org_id", "chart_account_id"],
    )
    op.execute("ALTER TABLE posting_account_mappings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE posting_account_mappings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY posting_account_mappings_tenant_isolation ON posting_account_mappings "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_posting_account_mappings_chart_account", table_name="posting_account_mappings")
    op.drop_table("posting_account_mappings")
