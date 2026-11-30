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
    op.create_table(
        "manual_journal_drafts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("created_by_account_id", sa.UUID(), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("posted_journal_entry_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_account_id"], ["accounts.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_manual_journal_drafts_org_status", "manual_journal_drafts", ["org_id", "status"])
    op.execute("ALTER TABLE manual_journal_drafts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE manual_journal_drafts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY manual_journal_drafts_tenant_isolation ON manual_journal_drafts "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS manual_journal_drafts_tenant_isolation ON manual_journal_drafts")
    op.drop_index("ix_manual_journal_drafts_org_status", table_name="manual_journal_drafts")
    op.drop_table("manual_journal_drafts")
    op.drop_constraint(
        "fk_approval_instances_requester_account_id_accounts",
        "approval_instances", type_="foreignkey"
    )
    op.drop_column("approval_instances", "requester_account_id")
