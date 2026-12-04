"""Link expense claims and policy limits to expenditure categories.

Both tables keep their free-text category, widened to fit a category's
name. The backfill links a row only when its text matches exactly one of the
organisation's expenditure categories by name, ignoring case and outer
spaces. No category is invented: a row that matches none (or more than one)
stays unlinked and behaves exactly as it did before.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261208expensecategory"
down_revision: Union[str, Sequence[str], None] = "20261207payrollexceptions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Category names are unique per organisation only case-sensitively, so a
# text matching two categories ("Travel" and "travel") is ambiguous and left
# unlinked. Module-level so tests/integration/test_expense_category_backfill.py
# can run the exact statements.
BACKFILL_EXPENSES = """
WITH matches AS (
    SELECT e.id AS expense_id, min(c.id::text)::uuid AS category_id
    FROM expenses e
    JOIN accounting_categories c
      ON c.org_id = e.org_id
     AND c.category_type = 'expenditure'
     AND lower(c.name) = lower(btrim(e.category))
    GROUP BY e.id
    HAVING count(*) = 1
)
UPDATE expenses e
SET accounting_category_id = m.category_id
FROM matches m
WHERE e.id = m.expense_id
"""

# Limits link the same way. If two limits match the same category ("Travel"
# and "travel" limits), neither is linked: both keep working on their text,
# as before.
BACKFILL_POLICY_LIMITS = """
WITH matches AS (
    SELECT l.id AS limit_id, min(c.id::text)::uuid AS category_id
    FROM expense_policy_limits l
    JOIN accounting_categories c
      ON c.org_id = l.org_id
     AND c.category_type = 'expenditure'
     AND lower(c.name) = lower(btrim(l.category))
    GROUP BY l.id
    HAVING count(*) = 1
),
one_limit_per_category AS (
    SELECT category_id FROM matches GROUP BY category_id HAVING count(*) = 1
)
UPDATE expense_policy_limits l
SET accounting_category_id = m.category_id
FROM matches m
JOIN one_limit_per_category o ON o.category_id = m.category_id
WHERE l.id = m.limit_id
"""


def upgrade() -> None:
    # accounting_categories.name is String(120); the claim keeps the name.
    op.alter_column("expenses", "category", type_=sa.String(120), existing_nullable=False)
    op.alter_column(
        "expense_policy_limits", "category", type_=sa.String(120), existing_nullable=False
    )

    op.add_column("expenses", sa.Column("accounting_category_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_expenses_accounting_category_id",
        "expenses",
        "accounting_categories",
        ["accounting_category_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_expenses_org_accounting_category", "expenses", ["org_id", "accounting_category_id"]
    )

    op.add_column(
        "expense_policy_limits", sa.Column("accounting_category_id", sa.UUID(), nullable=True)
    )
    op.create_foreign_key(
        "fk_expense_policy_limits_accounting_category_id",
        "expense_policy_limits",
        "accounting_categories",
        ["accounting_category_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    # A category has at most one limit.
    op.create_index(
        "uq_expense_policy_limit_accounting_category",
        "expense_policy_limits",
        ["org_id", "accounting_category_id"],
        unique=True,
        postgresql_where=sa.text("accounting_category_id IS NOT NULL"),
    )

    op.execute(BACKFILL_EXPENSES)
    op.execute(BACKFILL_POLICY_LIMITS)


def downgrade() -> None:
    op.drop_index("uq_expense_policy_limit_accounting_category", table_name="expense_policy_limits")
    op.drop_constraint(
        "fk_expense_policy_limits_accounting_category_id",
        "expense_policy_limits",
        type_="foreignkey",
    )
    op.drop_column("expense_policy_limits", "accounting_category_id")
    op.drop_index("ix_expenses_org_accounting_category", table_name="expenses")
    op.drop_constraint("fk_expenses_accounting_category_id", "expenses", type_="foreignkey")
    op.drop_column("expenses", "accounting_category_id")
    # Names longer than the original 64 characters are cut to fit.
    op.execute("UPDATE expenses SET category = left(category, 64)")
    op.execute("UPDATE expense_policy_limits SET category = left(category, 64)")
    op.alter_column("expenses", "category", type_=sa.String(64), existing_nullable=False)
    op.alter_column(
        "expense_policy_limits", "category", type_=sa.String(64), existing_nullable=False
    )
