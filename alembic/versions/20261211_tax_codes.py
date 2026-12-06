"""Create the tenant-scoped tax code catalogue (audit Phase 10, §21.2).

A tax code has no rate column: it names a VAT treatment or a withholding-tax
category, and its rate is resolved from the compliance rules for a country
and date. Its GL accounts come from the organisation's posting account
mappings for its purchase and sales roles. Nothing is backfilled.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261211taxcodes"
down_revision: Union[str, Sequence[str], None] = "20261210acctnumberranges"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "tax_codes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("treatment", sa.String(length=16), nullable=True),
        sa.Column("rule_category", sa.String(length=64), nullable=True),
        sa.Column("purchase_role", sa.String(length=64), nullable=False),
        sa.Column("sales_role", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_by", sa.UUID(), nullable=True),
        sa.CheckConstraint("kind IN ('vat', 'wht')", name="ck_tax_codes_kind"),
        sa.CheckConstraint(
            "(kind = 'vat' AND treatment IN ('standard', 'zero_rated', 'exempt', 'out_of_scope')"
            " AND rule_category IS NULL)"
            " OR (kind = 'wht' AND treatment IS NULL AND rule_category IS NOT NULL)",
            name="ck_tax_codes_rate_reference",
        ),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "code", name="uq_tax_codes_org_code"),
        sa.UniqueConstraint("org_id", "name", name="uq_tax_codes_org_name"),
    )
    op.create_index("ix_tax_codes_org_active", "tax_codes", ["org_id", "is_active"])
    op.execute("ALTER TABLE tax_codes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tax_codes FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tax_codes_tenant_isolation ON tax_codes "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_index("ix_tax_codes_org_active", table_name="tax_codes")
    op.drop_table("tax_codes")
