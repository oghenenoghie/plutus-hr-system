"""Add manual-journal approval type and account-level requester identity."""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "20261130manualjournal"
down_revision: Union[str, Sequence[str], None] = "20261130postingmaps"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TYPE approval_request_type ADD VALUE IF NOT EXISTS 'manual_journal'")
    op.add_column(
        "approval_instances",
        sa.Column("requester_account_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_approval_instances_requester_account_id_accounts",
        "approval_instances", "accounts", ["requester_account_id"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_approval_instances_requester_account_id_accounts",
        "approval_instances", type_="foreignkey"
    )
    op.drop_column("approval_instances", "requester_account_id")
