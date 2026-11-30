"""Create tenant-scoped accounting periods and close controls."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261130acctperiods"
down_revision: Union[str, Sequence[str], None] = "20261130doccats"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "accounting_periods",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("period_number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by", sa.UUID(), nullable=True),
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened_by", sa.UUID(), nullable=True),
        sa.Column("reopen_reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("period_number BETWEEN 1 AND 12", name="ck_accounting_period_number"),
        sa.CheckConstraint("start_date <= end_date", name="ck_accounting_period_dates"),
        sa.CheckConstraint("status IN ('open', 'closed')", name="ck_accounting_period_status"),
        sa.ForeignKeyConstraint(["org_id"], ["organisations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "fiscal_year", "period_number", name="uq_accounting_period_org_year_number"),
    )
    op.create_index(
        "ix_accounting_period_org_dates", "accounting_periods", ["org_id", "start_date", "end_date"]
    )
    op.execute("ALTER TABLE accounting_periods ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE accounting_periods FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY accounting_periods_tenant_isolation ON accounting_periods "
        "USING (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid) "
        "WITH CHECK (org_id = NULLIF(current_setting('app.current_org', true), '')::uuid)"
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_open_accounting_period()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE journal_day date;
        BEGIN
            SELECT entry_date INTO journal_day
            FROM journal_entries
            WHERE id = NEW.journal_entry_id AND org_id = NEW.org_id;
            IF journal_day IS NULL THEN
                RETURN NEW;
            END IF;
            IF EXISTS (
                SELECT 1 FROM accounting_periods
                WHERE org_id = NEW.org_id
                  AND start_date <= journal_day
                  AND end_date >= journal_day
                  AND status = 'closed'
            ) THEN
                RAISE EXCEPTION 'ledger posting is in closed accounting period %', journal_day
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_ledger_entries_open_accounting_period
        BEFORE INSERT ON ledger_entries
        FOR EACH ROW EXECUTE FUNCTION enforce_open_accounting_period();
        """
    )



def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_ledger_entries_open_accounting_period ON ledger_entries")
    op.execute("DROP FUNCTION IF EXISTS enforce_open_accounting_period()")
    op.drop_index("ix_accounting_period_org_dates", table_name="accounting_periods")
    op.drop_table("accounting_periods")
