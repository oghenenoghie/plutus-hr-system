"""Add maker-checker approval state to direct expenditures.

Revision ID: 20261216direxpapproval
Revises: 20261215directcat
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261216direxpapproval"
down_revision: Union[str, Sequence[str], None] = "20261215directcat"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # The PostgreSQL enum is shared by approval workflow configuration,
    # instances and decisions. Add the request type before it is used.
    op.execute("ALTER TYPE approval_request_type ADD VALUE IF NOT EXISTS 'direct_expenditure'")
    op.add_column(
        "direct_expenditures",
        sa.Column("status", sa.String(length=24), nullable=True),
    )
    # Historical direct expenditures were posted synchronously when created.
    # Preserve their accounting meaning; only new rows enter approval.
    op.execute("UPDATE direct_expenditures SET status = 'approved' WHERE status IS NULL")
    op.alter_column(
        "direct_expenditures",
        "status",
        existing_type=sa.String(length=24),
        nullable=False,
        server_default="pending_approval",
    )


def downgrade() -> None:
    op.drop_column("direct_expenditures", "status")
    # PostgreSQL does not support removing an enum value safely in-place.
