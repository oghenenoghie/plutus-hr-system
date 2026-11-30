import uuid
from collections.abc import Sequence
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.credit_note import CreditNote
from app.models.invoice import Invoice, InvoiceStatus
from app.domain.accounting.posting_rules import PostingLine
from app.models.journal_entry import JournalSourceType
from app.services.posting import post_journal
from app.services.posting_account_mappings import resolve_default_posting_code


def credited_vat(amount_minor: int, invoice: Invoice) -> int:
    """The VAT share of a credit of amount_minor against the invoice's total,
    rounded half up; a full credit takes back exactly the invoice's VAT."""
    if not invoice.vat_minor or not invoice.total_minor:
        return 0
    if amount_minor == invoice.total_minor:
        return invoice.vat_minor
    return (amount_minor * invoice.vat_minor * 2 + invoice.total_minor) // (2 * invoice.total_minor)


def credit_note_vat_parts(invoice: Invoice, amounts_in_order: Sequence[int]) -> list[int]:
    """The VAT each of an invoice's credit notes took back, in the order they
    were issued: its share of the credit, except that the credit which clears
    the invoice takes back whatever VAT is left, so rounding on earlier
    partial credits never leaves a kobo behind."""
    parts: list[int] = []
    credited = 0
    for amount in amounts_in_order:
        credited += amount
        if invoice.vat_minor and credited == invoice.total_minor:
            parts.append(invoice.vat_minor - sum(parts))
        else:
            parts.append(credited_vat(amount, invoice))
    return parts


def total_credited(db: Session, invoice_id: uuid.UUID) -> int:
    return int(
        db.scalar(
            select(func.coalesce(func.sum(CreditNote.amount_minor), 0)).where(
                CreditNote.invoice_id == invoice_id
            )
        )
        or 0
    )


def issue_credit_note(
    db: Session,
    invoice: Invoice,
    *,
    credit_note_number: str,
    issue_date: date,
    amount_minor: int,
    reason: str,
    actor_account_id: uuid.UUID | None = None,
) -> CreditNote:
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")
    if invoice.status not in (InvoiceStatus.SENT, InvoiceStatus.PAID):
        raise ValueError(
            f"can only credit a sent or paid invoice (this invoice is {invoice.status.value})"
        )
    already_credited = total_credited(db, invoice.id)
    if already_credited + amount_minor > invoice.total_minor:
        remaining = invoice.total_minor - already_credited
        raise ValueError(f"amount_minor exceeds the invoice's remaining balance ({remaining})")

    # A credit note is against what the customer owes, VAT included: it
    # takes back income and output VAT in the invoice's own proportion.
    earlier = db.scalars(
        select(CreditNote.amount_minor)
        .where(CreditNote.invoice_id == invoice.id)
        .order_by(CreditNote.created_at, CreditNote.id)
    ).all()
    vat_part = credit_note_vat_parts(invoice, [*earlier, amount_minor])[-1]
    accounts_receivable = resolve_default_posting_code(
        db, org_id=invoice.org_id, default_code="accounts_receivable"
    )
    lines = [
        PostingLine(invoice.revenue_account_code, debit_minor=amount_minor - vat_part),
        PostingLine(accounts_receivable, credit_minor=amount_minor),
    ]
    if vat_part:
        vat_payable = resolve_default_posting_code(
            db, org_id=invoice.org_id, default_code="vat_payable"
        )
        lines.insert(1, PostingLine(vat_payable, debit_minor=vat_part))

    credit_note = CreditNote(
        org_id=invoice.org_id,
        invoice_id=invoice.id,
        credit_note_number=credit_note_number,
        issue_date=issue_date,
        amount_minor=amount_minor,
        reason=reason,
    )
    db.add(credit_note)
    db.flush()
    post_journal(
        db,
        org_id=invoice.org_id,
        entry_date=issue_date,
        source_type=JournalSourceType.CREDIT_NOTE,
        source_id=credit_note.id,
        source_event="credit_note.issued",
        description=f"Credit note {credit_note_number} against invoice {invoice.invoice_number}",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    db.flush()
    return credit_note
