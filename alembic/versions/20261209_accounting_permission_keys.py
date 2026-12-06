"""Permission keys for the accounting and finance routes.

The accounting and finance routes that checked roles directly now check a
permission instead (app/domain/permissions.py). This adds the new keys to
the permission-override enum, so an organisation can grant or revoke them
per membership like any other permission. Role defaults live in code; no
table, column or data change.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "20261209permissionkeys"
down_revision: Union[str, Sequence[str], None] = "20261208expensecategory"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_PERMISSIONS = (
    "accounting.view",
    "accounting.financial_statements.view",
    "accounting.payables.manage",
    "accounting.receivables.manage",
    "accounting.banking.manage",
    "accounting.assets.manage",
    "accounting.budgets.manage",
    "accounting.close_period",
    "accounting.settings.manage",
    "tax.settings.manage",
    "tax.remittances.manage",
    "expenses.view",
    "expenses.manage",
    "audit.view",
)


def upgrade() -> None:
    for value in _NEW_PERMISSIONS:
        op.execute(
            f"ALTER TYPE membership_permission_override_permission ADD VALUE IF NOT EXISTS '{value}'"
        )


def downgrade() -> None:
    """PostgreSQL cannot drop a value from an enum type, so the values stay;
    removing every override that uses one returns the database to its
    earlier behaviour."""
    values = ", ".join(f"'{value}'" for value in _NEW_PERMISSIONS)
    op.execute(
        f"DELETE FROM membership_permission_overrides WHERE permission::text IN ({values})"
    )
