"""Add private attachments to vendor bills."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261201billattach"
down_revision: Union[str, Sequence[str], None] = "20261130acctperiods"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bill_attachments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("bill_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("uploaded_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bill_id"], ["bills.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("size_bytes > 0", name="ck_bill_attachments_size_positive"),
    )
    op.create_index("ix_bill_attachments_org_bill", "bill_attachments", ["org_id", "bill_id"])
    op.execute("ALTER TABLE bill_attachments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE bill_attachments FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY bill_attachments_tenant_isolation ON bill_attachments "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_bill_attachments_org_bill", table_name="bill_attachments")
    op.drop_table("bill_attachments")
