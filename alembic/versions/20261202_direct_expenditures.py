"""Record direct cash and bank expenditures with balanced journals."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261202directexp"
down_revision: Union[str, Sequence[str], None] = "20261201billattach"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "direct_expenditures",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("expense_account_id", sa.UUID(), nullable=False),
        sa.Column("bank_account_id", sa.UUID(), nullable=True),
        sa.Column("expense_account_code", sa.String(64), nullable=False),
        sa.Column("payment_account_code", sa.String(64), nullable=False),
        sa.Column("payment_method", sa.String(16), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("payee", sa.String(255), nullable=True),
        sa.Column("reference", sa.String(100), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("expenditure_date", sa.Date(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["expense_account_id"], ["chart_accounts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["bank_account_id"], ["company_bank_accounts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("amount_minor > 0", name="ck_direct_expenditure_amount_positive"),
        sa.CheckConstraint("payment_method IN ('cash', 'bank')", name="ck_direct_expenditure_payment_method"),
        sa.CheckConstraint(
            "(payment_method = 'cash' AND bank_account_id IS NULL) OR "
            "(payment_method = 'bank' AND bank_account_id IS NOT NULL)",
            name="ck_direct_expenditure_payment_account",
        ),
    )
    op.create_index("ix_direct_expenditures_org_date", "direct_expenditures", ["org_id", "expenditure_date"])
    op.execute("ALTER TABLE direct_expenditures ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE direct_expenditures FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY direct_expenditures_tenant_isolation ON direct_expenditures "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_direct_expenditures_org_date", table_name="direct_expenditures")
    op.drop_table("direct_expenditures")
