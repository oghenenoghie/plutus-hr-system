import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class DirectReceipt(Base):
    """Income received straight into cash or a company bank account, with no
    invoice: interest, a scrap sale, a refund from a supplier. The income
    side of DirectExpenditure.

    Posted at once: Dr the cash or bank ledger account (total_minor), Cr the
    income category's revenue account (amount_minor) and, when VAT was
    charged, Cr output VAT (vat_minor, as entered; no rate is applied).
    Cancelling reverses that journal (reverse_journal) and keeps the row,
    marked cancelled, so both journals stay traceable to it.
    """

    __tablename__ = "direct_receipts"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_direct_receipt_amount_positive"),
        CheckConstraint("vat_minor >= 0", name="ck_direct_receipt_vat_not_negative"),
        CheckConstraint("total_minor = amount_minor + vat_minor", name="ck_direct_receipt_total"),
        CheckConstraint("payment_method IN ('cash', 'bank')", name="ck_direct_receipt_method"),
        CheckConstraint(
            "(payment_method = 'cash' AND bank_account_id IS NULL) OR "
            "(payment_method = 'bank' AND bank_account_id IS NOT NULL)",
            name="ck_direct_receipt_payment_account",
        ),
        CheckConstraint(
            "(cancelled_at IS NULL AND reversal_journal_entry_id IS NULL) OR "
            "(cancelled_at IS NOT NULL AND reversal_journal_entry_id IS NOT NULL "
            "AND cancellation_reason IS NOT NULL)",
            name="ck_direct_receipt_cancellation",
        ),
        Index("ix_direct_receipts_org_date", "org_id", "receipt_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("organisations.id", ondelete="CASCADE"), nullable=False
    )
    income_category_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("accounting_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # The category's name and revenue account when the receipt was posted:
    # the category can be renamed or remapped later, the journal can't.
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    revenue_account_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("chart_accounts.id", ondelete="RESTRICT"), nullable=False
    )
    revenue_account_code: Mapped[str] = mapped_column(String(64), nullable=False)
    bank_account_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("company_bank_accounts.id", ondelete="RESTRICT")
    )
    # The cash or bank ledger account the money went into.
    payment_account_code: Mapped[str] = mapped_column(String(64), nullable=False)
    payment_method: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    payer: Mapped[str | None] = mapped_column(String(255))
    reference: Mapped[str | None] = mapped_column(String(100))
    # Net of VAT. total_minor is what was received.
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    vat_minor: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    receipt_date: Mapped[date] = mapped_column(Date, nullable=False)
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False
    )

    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL")
    )
    cancellation_reason: Mapped[str | None] = mapped_column(String(500))
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT")
    )

    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def status(self) -> str:
        return "cancelled" if self.cancelled_at is not None else "posted"
