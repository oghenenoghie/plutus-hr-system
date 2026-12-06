import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class LedgerStatementLine(Base):
    """One line from an external bank statement, entered manually (this app
    has no live bank feed) against one of the org's cash-type ledger
    accounts (account_code, a free-text tag matching LedgerEntry.account —
    "cash" by default, but an org can reconcile more than one bank account
    if it uses more than one cash-type ChartAccount code). amount_minor is
    signed the same way a cash-account ledger contribution is: positive
    for a deposit (an inflow, debit to cash), negative for a withdrawal.
    matched_ledger_entry_id, matched_at and matched_by record a match to a
    LedgerEntry made while this reconciliation was still open.

    Named Ledger* (and kept at a distinct table from bank_statement_lines)
    because this is a separate, org-wide-by-account-code reconciliation
    feature from CompanyBankAccount's own per-bank-account statement lines
    (see app/models/bank_statement_line.py) — the two were built
    independently and happen to overlap in scope, not in schema.

    Frozen (audit Phase 8, A16): the app no longer writes this table. Its
    rows are kept and shown read-only (app/services/ledger_reconciliation.py)
    so unmatched lines can be re-entered in the bank-account reconciliation.
    """

    __tablename__ = "ledger_statement_lines"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("organisations.id", ondelete="CASCADE"), nullable=False
    )
    account_code: Mapped[str] = mapped_column(String(64), nullable=False)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    external_reference: Mapped[str | None] = mapped_column(String(255))

    matched_ledger_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("ledger_entries.id", ondelete="SET NULL")
    )
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    matched_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL")
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
