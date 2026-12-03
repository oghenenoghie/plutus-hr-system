import uuid
from datetime import UTC, date, datetime
from typing import TypedDict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.chart_account import AccountType, ChartAccount
from app.models.credit_note import CreditNote
from app.models.invoice import Invoice, InvoiceStatus
from app.models.journal_entry import JournalEntry, JournalSourceType
from app.models.ledger import LedgerEntry
from app.services.posting import post_journal, reverse_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


class InvoiceReceiptRow(TypedDict):
    id: uuid.UUID
    payment_date: date
    amount_minor: int
    cash_account_code: str
    reversed: bool
    reversal_id: uuid.UUID | None
    description: str


def invoice_receipts(
    db: Session, invoice: Invoice, *, through_date: date | None = None
) -> list[InvoiceReceiptRow]:
    query = select(JournalEntry).where(
        JournalEntry.org_id == invoice.org_id,
        JournalEntry.source_type == JournalSourceType.CUSTOMER_PAYMENT,
        JournalEntry.source_id == invoice.id,
    )
    if through_date is not None:
        query = query.where(JournalEntry.entry_date <= through_date)
    journals = list(db.scalars(query.order_by(JournalEntry.entry_date, JournalEntry.created_at)))
    result: list[InvoiceReceiptRow] = []
    for journal in journals:
        reversal_query = select(JournalEntry.id).where(
            JournalEntry.org_id == invoice.org_id,
            JournalEntry.reversal_of_id == journal.id,
        )
        # A historical statement must not treat a receipt as reversed before
        # the reversal was actually posted.
        if through_date is not None:
            reversal_query = reversal_query.where(JournalEntry.entry_date <= through_date)
        reversed_by = db.scalar(reversal_query)
        amount = int(
            db.scalar(
                select(func.coalesce(func.sum(LedgerEntry.debit_minor), 0)).where(
                    LedgerEntry.org_id == invoice.org_id,
                    LedgerEntry.journal_entry_id == journal.id,
                )
            )
            or 0
        )
        cash_account = db.scalar(
            select(LedgerEntry.account)
            .where(
                LedgerEntry.org_id == invoice.org_id,
                LedgerEntry.journal_entry_id == journal.id,
                LedgerEntry.debit_minor > 0,
            )
            .limit(1)
        )
        result.append(
            {
                "id": journal.id,
                "payment_date": journal.entry_date,
                "amount_minor": amount,
                "cash_account_code": cash_account or "cash",
                "reversed": reversed_by is not None,
                "reversal_id": reversed_by,
                "description": journal.description,
            }
        )
    return result


def invoice_balance(db: Session, invoice: Invoice, *, as_of: date | None = None) -> tuple[int, int]:
    credit_query = select(func.coalesce(func.sum(CreditNote.amount_minor), 0)).where(
        CreditNote.invoice_id == invoice.id
    )
    if as_of is not None:
        credit_query = credit_query.where(CreditNote.issue_date <= as_of)
    credited = int(db.scalar(credit_query) or 0)
    receipts = invoice_receipts(db, invoice, through_date=as_of)
    received = sum(item["amount_minor"] for item in receipts if not item["reversed"])
    return received, max(0, invoice.total_minor - credited - received)


def record_invoice_receipt(
    db: Session,
    invoice: Invoice,
    *,
    amount_minor: int,
    cash_account_code: str = "cash",
    actor_account_id: uuid.UUID | None = None,
) -> JournalEntry:
    if invoice.status not in (InvoiceStatus.SENT, InvoiceStatus.PAID):
        raise ValueError("only a sent or partially paid invoice can receive a payment")
    if amount_minor <= 0:
        raise ValueError("payment amount must be positive")
    _received, outstanding = invoice_balance(db, invoice)
    if outstanding <= 0:
        raise ValueError("invoice has no outstanding balance")
    if amount_minor > outstanding:
        raise ValueError(f"payment exceeds the outstanding balance ({outstanding})")

    if cash_account_code == "cash":
        cash_code = resolve_default_posting_code(db, org_id=invoice.org_id, default_code="cash")
    else:
        account = db.scalar(
            select(ChartAccount).where(
                ChartAccount.org_id == invoice.org_id,
                ChartAccount.code == cash_account_code,
                ChartAccount.type == AccountType.ASSET,
                ChartAccount.is_active.is_(True),
                ChartAccount.is_posting.is_(True),
            )
        )
        if account is None:
            raise ValueError(
                "payment account must be an active posting asset account in this organisation"
            )
        cash_code = account.code

    ar_code = resolve_default_posting_code(
        db, org_id=invoice.org_id, default_code="accounts_receivable"
    )
    payment_id = uuid.uuid4()
    journal = post_journal(
        db,
        org_id=invoice.org_id,
        entry_date=today_lagos(),
        source_type=JournalSourceType.CUSTOMER_PAYMENT,
        source_id=invoice.id,
        source_event=f"invoice.payment:{payment_id}",
        description=f"Receipt {payment_id} for invoice {invoice.invoice_number}",
        actor_account_id=actor_account_id,
        lines=[
            PostingLine(cash_code, debit_minor=amount_minor),
            PostingLine(ar_code, credit_minor=amount_minor),
        ],
    )
    _received, remaining = invoice_balance(db, invoice)
    if remaining == 0:
        invoice.status = InvoiceStatus.PAID
        invoice.paid_at = journal.created_at or datetime.now(UTC)
    else:
        invoice.status = InvoiceStatus.SENT
        invoice.paid_at = None
    db.add(invoice)
    db.flush()
    return journal


def reverse_invoice_receipt(
    db: Session,
    invoice: Invoice,
    *,
    payment_id: uuid.UUID,
    reason: str,
    actor_account_id: uuid.UUID | None = None,
) -> JournalEntry:
    payment = db.get(JournalEntry, payment_id)
    if (
        payment is None
        or payment.org_id != invoice.org_id
        or payment.source_type != JournalSourceType.CUSTOMER_PAYMENT
        or payment.source_id != invoice.id
    ):
        raise ValueError("receipt not found for this invoice")
    reversal = reverse_journal(
        db,
        org_id=invoice.org_id,
        journal_id=payment.id,
        reversal_date=today_lagos(),
        reason=reason,
        actor_account_id=actor_account_id,
        line_description=f"reversal of receipt for invoice {invoice.invoice_number}",
    )
    _received, outstanding = invoice_balance(db, invoice)
    if outstanding == 0:
        invoice.status = InvoiceStatus.PAID
        invoice.paid_at = invoice.paid_at or reversal.created_at or datetime.now(UTC)
    else:
        invoice.status = InvoiceStatus.SENT
        invoice.paid_at = None
    db.add(invoice)
    db.flush()
    return reversal
