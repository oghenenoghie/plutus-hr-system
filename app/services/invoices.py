import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.domain.accounting.tax_codes import RateStatus, TaxKind, resolve_rate
from app.domain.accounting.vat import VatTreatment, compute_vat, resolve_vat
from app.models.chart_account import AccountType, ChartAccount
from app.models.department import Department
from app.models.invoice import Invoice, InvoiceStatus
from app.models.journal_entry import JournalEntry, JournalSourceType
from app.models.ledger import LedgerEntry
from app.models.tax_code import TaxCode
from app.services.accounting_categories import validate_category_for_document
from app.services.chart_accounts import seed_vat_accounts
from app.services.credit_notes import total_credited
from app.services.customer_invoice_payments import invoice_balance
from app.services.jurisdiction import organisation_country
from app.services.posting import ensure_journal_header, post_journal, reverse_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


def _revenue_account_or_raise(db: Session, *, org_id: uuid.UUID, code: str) -> ChartAccount:
    account = db.scalar(
        select(ChartAccount).where(ChartAccount.org_id == org_id, ChartAccount.code == code)
    )
    if account is None or account.type != AccountType.REVENUE:
        raise ValueError(f"{code!r} is not a known revenue account")
    return account


def _tax_code_rate(
    db: Session,
    *,
    org_id: uuid.UUID,
    tax_code_id: uuid.UUID,
    expected_kind: TaxKind,
    on: date,
) -> tuple[TaxCode, int]:
    """Resolve an active tenant tax code for a transaction date.

    The document stores the selected code and the resolved rate snapshot;
    the catalogue itself never stores a rate.
    """
    code = db.scalar(select(TaxCode).where(TaxCode.id == tax_code_id, TaxCode.org_id == org_id))
    if code is None:
        raise ValueError("tax code not found in this organisation")
    if not code.is_active:
        raise ValueError(f"tax code {code.code} is inactive")
    if code.kind != expected_kind.value:
        raise ValueError(f"select a {expected_kind.value.upper()} tax code")
    resolved = resolve_rate(
        expected_kind,
        treatment=code.treatment,
        rule_category=code.rule_category,
        country_code=organisation_country(db, org_id),
        on=on,
    )
    if resolved.status is RateStatus.UNAVAILABLE or resolved.rate_ppm is None:
        raise ValueError(resolved.reference)
    if len(resolved.components) > 1:
        raise ValueError(
            "this tax code resolves to multiple tax components; "
            "multi-component document calculations are not supported yet"
        )
    return code, resolved.rate_ppm


INVOICE_NUMBER_PREFIX = "INV-"
_INVOICE_NUMBER_DIGITS = 4


def invoice_payment_totals(db: Session, invoice: Invoice) -> dict[str, int]:
    """Return cumulative posted receipts and the invoice's open balance.

    Reversed receipt journals are excluded; the immutable ledger remains the
    source of truth, so no mutable payment total can drift from accounting.
    """
    reversed_journals = select(JournalEntry.reversal_of_id).where(
        JournalEntry.org_id == invoice.org_id,
        JournalEntry.reversal_of_id.is_not(None),
    )
    paid_minor = int(
        db.scalar(
            select(func.coalesce(func.sum(LedgerEntry.credit_minor), 0))
            .join(JournalEntry, JournalEntry.id == LedgerEntry.journal_entry_id)
            .where(
                JournalEntry.org_id == invoice.org_id,
                JournalEntry.source_type == JournalSourceType.CUSTOMER_PAYMENT,
                JournalEntry.source_id == invoice.id,
                JournalEntry.id.not_in(reversed_journals),
                LedgerEntry.org_id == invoice.org_id,
            )
        )
        or 0
    )
    credited_minor = total_credited(db, invoice.id)
    return {
        "amount_paid_minor": paid_minor,
        "balance_due_minor": max(invoice.total_minor - credited_minor - paid_minor, 0),
    }


def next_invoice_number(db: Session, *, org_id: uuid.UUID) -> str:
    """One more than the highest INV-nnnn number the org has used, so a
    number typed by hand (INV-0042) moves the sequence on and nothing is
    issued twice. Numbers in another form are left out of the count."""
    highest = 0
    for number in db.scalars(
        select(Invoice.invoice_number).where(
            Invoice.org_id == org_id, Invoice.invoice_number.startswith(INVOICE_NUMBER_PREFIX)
        )
    ):
        suffix = number[len(INVOICE_NUMBER_PREFIX) :]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return f"{INVOICE_NUMBER_PREFIX}{highest + 1:0{_INVOICE_NUMBER_DIGITS}d}"


def register_invoice(
    db: Session,
    *,
    org_id: uuid.UUID,
    customer_id: uuid.UUID,
    invoice_number: str | None,
    issue_date: date,
    due_date: date,
    revenue_account_code: str,
    amount_minor: int,
    description: str | None = None,
    vat_treatment: VatTreatment | None = None,
    vat_rate_name: str | None = None,
    vat_rate_ppm: int | None = None,
    vat_tax_code_id: uuid.UUID | None = None,
    accounting_category_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
) -> Invoice:
    """amount_minor is the net amount; VAT is worked out on it at the rate
    the treatment gives (app.domain.accounting.vat) and stored with it."""
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")
    if due_date < issue_date:
        raise ValueError("due_date cannot be before issue_date")
    _revenue_account_or_raise(db, org_id=org_id, code=revenue_account_code)
    department = None
    if department_id is not None:
        department = db.scalar(
            select(Department).where(
                Department.id == department_id,
                Department.org_id == org_id,
            )
        )
        if department is None:
            raise ValueError("department not found in this organisation")
    if accounting_category_id is not None:
        validate_category_for_document(
            db,
            org_id=org_id,
            category_id=accounting_category_id,
            category_type="income",
            account_code=revenue_account_code,
        )
    rate_name: str | None
    rate_ppm: int
    if vat_tax_code_id is not None:
        if vat_treatment is not None or vat_rate_name is not None or vat_rate_ppm is not None:
            raise ValueError("choose a VAT tax code or a manual VAT treatment, not both")
        vat_code, rate_ppm = _tax_code_rate(
            db,
            org_id=org_id,
            tax_code_id=vat_tax_code_id,
            expected_kind=TaxKind.VAT,
            on=issue_date,
        )
        if vat_code.treatment not in {"standard", "zero_rated", "exempt"}:
            raise ValueError("this VAT treatment isn't supported on invoices yet")
        vat_treatment = VatTreatment(vat_code.treatment)
        rate_name = vat_code.name[:64]
    else:
        rate_name, rate_ppm = resolve_vat(
            treatment=vat_treatment,
            country_code=organisation_country(db, org_id),
            issue_date=issue_date,
            rate_name=vat_rate_name,
            rate_ppm=vat_rate_ppm,
        )
    vat_minor = compute_vat(amount_minor, rate_ppm)
    cleaned_number = (invoice_number or "").strip()
    if cleaned_number:
        invoice_number = cleaned_number
    else:
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"invoice_number:{org_id}"},
        )
        invoice_number = next_invoice_number(db, org_id=org_id)

    invoice = Invoice(
        org_id=org_id,
        customer_id=customer_id,
        invoice_number=invoice_number,
        issue_date=issue_date,
        due_date=due_date,
        revenue_account_code=revenue_account_code,
        accounting_category_id=accounting_category_id,
        department_id=department.id if department else None,
        amount_minor=amount_minor,
        vat_tax_code_id=vat_tax_code_id,
        vat_treatment=vat_treatment.value if vat_treatment is not None else None,
        vat_rate_name=rate_name,
        vat_rate_ppm=rate_ppm,
        vat_minor=vat_minor,
        total_minor=amount_minor + vat_minor,
        description=description,
    )
    db.add(invoice)
    db.flush()
    return invoice


def send_invoice(
    db: Session,
    invoice: Invoice,
    *,
    actor_account_id: uuid.UUID | None = None,
) -> Invoice:
    if invoice.status != InvoiceStatus.DRAFT:
        raise ValueError(
            f"only a draft invoice can be sent (this invoice is {invoice.status.value})"
        )

    accounts_receivable = resolve_default_posting_code(
        db, org_id=invoice.org_id, default_code="accounts_receivable"
    )
    lines = [
        PostingLine(accounts_receivable, debit_minor=invoice.total_minor),
        PostingLine(
            invoice.revenue_account_code,
            credit_minor=invoice.amount_minor,
            department_id=invoice.department_id,
        ),
    ]
    if invoice.vat_minor:
        seed_vat_accounts(db, org_id=invoice.org_id)
        vat_payable = resolve_default_posting_code(
            db, org_id=invoice.org_id, default_code="vat_payable"
        )
        lines.append(PostingLine(vat_payable, credit_minor=invoice.vat_minor))

    post_journal(
        db,
        org_id=invoice.org_id,
        entry_date=invoice.issue_date,
        source_type=JournalSourceType.INVOICE,
        source_id=invoice.id,
        source_event="invoice.sent",
        description=f"Invoice {invoice.invoice_number} sent",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    invoice.status = InvoiceStatus.SENT
    db.add(invoice)
    db.flush()
    return invoice


def record_invoice_payment(
    db: Session,
    invoice: Invoice,
    *,
    cash_account_code: str = "cash",
    amount_minor: int | None = None,
    actor_account_id: uuid.UUID | None = None,
) -> Invoice:
    # Serialize concurrent receipts so two requests cannot both spend the same balance.
    db.refresh(invoice, with_for_update=True)
    if invoice.status != InvoiceStatus.SENT:
        raise ValueError(
            f"only a sent invoice can receive a payment (this invoice is {invoice.status.value})"
        )

    totals = invoice_payment_totals(db, invoice)
    remaining_minor = totals["balance_due_minor"]
    _, remaining_minor = invoice_balance(db, invoice)
    if remaining_minor <= 0:
        raise ValueError("invoice has no remaining balance after payments and credit notes")
    payment_minor = remaining_minor if amount_minor is None else amount_minor
    if payment_minor <= 0:
        raise ValueError("payment amount must be positive")
    if payment_minor > remaining_minor:
        raise ValueError(
            f"payment amount exceeds the invoice's remaining balance ({remaining_minor})"
        )

    if cash_account_code == "cash":
        resolved_cash_code = resolve_default_posting_code(
            db, org_id=invoice.org_id, default_code="cash"
        )
    else:
        payment_account = db.scalar(
            select(ChartAccount).where(
                ChartAccount.org_id == invoice.org_id,
                ChartAccount.code == cash_account_code,
                ChartAccount.type == AccountType.ASSET,
                ChartAccount.category == "current_asset",
                ChartAccount.account_number.startswith("10"),
                ChartAccount.code != "accounts_receivable",
                ChartAccount.is_active.is_(True),
                ChartAccount.is_posting.is_(True),
            )
        )
        if payment_account is None:
            raise ValueError(
                "payment account must be an active posting cash/bank asset account in this organisation"
            )
        resolved_cash_code = payment_account.code
    accounts_receivable = resolve_default_posting_code(
        db, org_id=invoice.org_id, default_code="accounts_receivable"
    )
    post_journal(
        db,
        org_id=invoice.org_id,
        entry_date=today_lagos(),
        source_type=JournalSourceType.CUSTOMER_PAYMENT,
        source_id=invoice.id,
        source_event=f"invoice.payment.{uuid.uuid4()}",
        description=f"Payment of {payment_minor} for invoice {invoice.invoice_number}",
        actor_account_id=actor_account_id,
        lines=[
            PostingLine(resolved_cash_code, debit_minor=payment_minor),
            PostingLine(accounts_receivable, credit_minor=payment_minor),
        ],
    )
    if payment_minor == remaining_minor:
        invoice.status = InvoiceStatus.PAID
        invoice.paid_at = datetime.now(UTC)
    db.add(invoice)
    db.flush()
    return invoice


def void_invoice(
    db: Session,
    invoice: Invoice,
    *,
    actor_account_id: uuid.UUID | None = None,
) -> Invoice:
    if invoice.status == InvoiceStatus.DRAFT:
        invoice.status = InvoiceStatus.VOID
        db.add(invoice)
        db.flush()
        return invoice

    if invoice.status == InvoiceStatus.PAID:
        raise ValueError(
            "a paid invoice cannot be voided; issue a credit note and record any refund"
        )
    if invoice_payment_totals(db, invoice)["amount_paid_minor"] > 0:
        raise ValueError(
            "an invoice with recorded receipts cannot be voided; issue a credit note and record any refund"
        )
    if invoice.status != InvoiceStatus.SENT:
        raise ValueError(f"invoice is {invoice.status.value} and cannot be voided")

    if total_credited(db, invoice.id) > 0:
        raise ValueError(
            "an invoice with credit notes cannot be voided; reverse the credit-note workflow first"
        )

    journal_id = db.scalar(
        select(JournalEntry.id).where(
            JournalEntry.org_id == invoice.org_id,
            JournalEntry.source_type == JournalSourceType.INVOICE,
            JournalEntry.source_id == invoice.id,
            JournalEntry.source_event == "invoice.sent",
        )
    )
    if journal_id is None:
        # Adopt a pre-header journal from the legacy posting path. This
        # preserves cancellation support for invoices sent before migration.
        journal_id = db.scalar(
            select(LedgerEntry.journal_entry_id)
            .where(
                LedgerEntry.org_id == invoice.org_id,
                LedgerEntry.description == f"Invoice {invoice.invoice_number} sent",
            )
            .limit(1)
        )
        if journal_id is None:
            raise ValueError("the sent invoice has no journal to reverse")
        ensure_journal_header(db, org_id=invoice.org_id, journal_entry_id=journal_id)

    reverse_journal(
        db,
        org_id=invoice.org_id,
        journal_id=journal_id,
        reversal_date=today_lagos(),
        reason=f"invoice {invoice.invoice_number} cancelled",
        actor_account_id=actor_account_id,
        line_description=f"reversal of invoice {invoice.invoice_number}",
    )
    invoice.status = InvoiceStatus.VOID
    db.add(invoice)
    db.flush()
    return invoice
