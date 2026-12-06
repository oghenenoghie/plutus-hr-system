"""Add department attribution to non-payroll accounting documents."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261213deptpost"
down_revision: Union[str, Sequence[str], None] = "20261212taxdoclinks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for table in ("bills", "invoices", "direct_expenditures"):
        op.add_column(table, sa.Column("department_id", sa.UUID(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_department_id",
            table,
            "departments",
            ["department_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        op.create_index(f"ix_{table}_department_id", table, ["department_id"])


def downgrade() -> None:
    for table in ("direct_expenditures", "invoices", "bills"):
        op.drop_index(f"ix_{table}_department_id", table_name=table)
        op.drop_constraint(f"fk_{table}_department_id", table, type_="foreignkey")
        op.drop_column(table, "department_id")
