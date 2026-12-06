"""Let each organisation change the account-number range of each category.

Adds accounting_settings.account_number_ranges, holding only the categories
whose range differs from the default in app/domain/accounting/numbering.py.
NULL means every category uses its default range. Nothing is backfilled and
no account is renumbered: existing organisations keep their numbers.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "20261210acctnumberranges"
down_revision: Union[str, Sequence[str], None] = "20261209permissionkeys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "accounting_settings",
        sa.Column("account_number_ranges", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("accounting_settings", "account_number_ranges")
