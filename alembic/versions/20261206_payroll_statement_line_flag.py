"""Explicitly classify statement lines for payroll reconciliation."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261206payrollflag"
down_revision: Union[str, Sequence[str], None] = "20261205payrollbank"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "bank_statement_lines",
        sa.Column("is_payroll", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("bank_statement_lines", "is_payroll")
