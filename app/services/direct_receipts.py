import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.accounting_category import AccountingCategory
from app.models.chart_account import AccountType, ChartAccount
from app.models.company_bank_account import CompanyBankAccount
from app.models.direct_receipt import DirectReceipt
from app.models.journal_entry import JournalSourceType
from app.services.chart_accounts import seed_default_chart_of_accounts, seed_vat_accounts
from app.services.posting import post_journal, reverse_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


class DirectReceiptNotFoundError(LookupError):
    """The routers map it to 404."""


def _income_category(
    db: Session, *, org_id: uuid.UUID, category_id: uuid.UUID
) -> tuple[AccountingCategory, ChartAccount]:
    category = db.scalar(
        select(AccountingCategory).where(
            AccountingCategory.id == category_id,
            AccountingCategory.org_id == org_id,
            AccountingCategory.category_type == "income",
            AccountingCategory.is_active.is_(True),
        )
    )
    if category is None:
        raise ValueError("select an active income category belonging to this organisation")
    account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == category.chart_account_id,
            ChartAccount.org_id == org_id,
            ChartAccount.type == AccountType.REVENUE,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if account is None:
        raise ValueError(
            "the income category is mapped to an account that is not an active posting "
            "revenue account; map it to one before recording receipts against it"
        )
    return category, account


def _deposit_account_code(
    db: Session, *, org_id: uuid.UUID, payment_method: str, bank_account_id: uuid.UUID | None
) -> tuple[str, CompanyBankAccount | None]:
    if payment_method == "bank":
        bank_account = db.scalar(
            select(CompanyBankAccount).where(
                CompanyBankAccount.id == bank_account_id,
                CompanyBankAccount.org_id == org_id,
            )
        )
        if bank_account is None:
            raise ValueError("company bank account not found")
        code = bank_account.chart_account_code
    else:
        bank_account = None
        code = "cash"
    ledger_account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.org_id == org_id,
            ChartAccount.code == code,
            ChartAccount.type == AccountType.ASSET,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if ledger_account is None:
        raise ValueError("the selected cash or bank ledger account is not active and postable")
    return code, bank_account


def create_direct_receipt(
    db: Session,
    *,
    org_id: uuid.UUID,
    actor_account_id: uuid.UUID,
    income_category_id: uuid.UUID,
    payment_method: str,
    bank_account_id: uuid.UUID | None,
    description: str,
    payer: str | None,
    reference: str | None,
    amount_minor: int,
    vat_minor: int,
    receipt_date: date,
) -> DirectReceipt:
    """Record income received without an invoice and post it at once: Dr the
    cash or bank account with what was received, Cr the income category's
    revenue account with the net amount, and Cr output VAT with the VAT
    entered. The posting service refuses a date in a closed period."""
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")
    if vat_minor < 0:
        raise ValueError("vat_minor cannot be negative")
    if not description.strip():
        raise ValueError("description is required")
    if payment_method not in {"cash", "bank"}:
        raise ValueError("payment_method must be cash or bank")
    if payment_method == "bank" and bank_account_id is None:
        raise ValueError("select the company bank account the money was received into")
    if payment_method == "cash" and bank_account_id is not None:
        raise ValueError("cash receipts must not include a bank account")

    category, revenue_account = _income_category(db, org_id=org_id, category_id=income_category_id)
    seed_default_chart_of_accounts(db, org_id=org_id)
    deposit_code, bank_account = _deposit_account_code(
        db, org_id=org_id, payment_method=payment_method, bank_account_id=bank_account_id
    )

    total_minor = amount_minor + vat_minor
    lines = [
        PostingLine(deposit_code, debit_minor=total_minor),
        PostingLine(revenue_account.code, credit_minor=amount_minor),
    ]
    if vat_minor:
        seed_vat_accounts(db, org_id=org_id)
        vat_payable = resolve_default_posting_code(db, org_id=org_id, default_code="vat_payable")
        lines.append(PostingLine(vat_payable, credit_minor=vat_minor))

    receipt_id = uuid.uuid4()
    journal = post_journal(
        db,
        org_id=org_id,
        entry_date=receipt_date,
        source_type=JournalSourceType.RECEIPT,
        source_id=receipt_id,
        source_event="direct_receipt.received",
        reference=reference.strip() if reference else None,
        description=f"Direct receipt: {category.name} — {description.strip()}",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    receipt = DirectReceipt(
        id=receipt_id,
        org_id=org_id,
        income_category_id=category.id,
        category=category.name,
        revenue_account_id=revenue_account.id,
        revenue_account_code=revenue_account.code,
        bank_account_id=bank_account.id if bank_account else None,
        payment_account_code=deposit_code,
        payment_method=payment_method,
        description=description.strip(),
        payer=payer.strip() if payer and payer.strip() else None,
        reference=reference.strip() if reference and reference.strip() else None,
        amount_minor=amount_minor,
        vat_minor=vat_minor,
        total_minor=total_minor,
        receipt_date=receipt_date,
        journal_entry_id=journal.id,
        created_by=actor_account_id,
    )
    db.add(receipt)
    db.flush()
    return receipt


def get_direct_receipt(db: Session, *, org_id: uuid.UUID, receipt_id: uuid.UUID) -> DirectReceipt:
    receipt = db.scalar(
        select(DirectReceipt).where(DirectReceipt.id == receipt_id, DirectReceipt.org_id == org_id)
    )
    if receipt is None:
        raise DirectReceiptNotFoundError("direct receipt not found")
    return receipt


def cancel_direct_receipt(
    db: Session,
    receipt: DirectReceipt,
    *,
    reason: str,
    actor_account_id: uuid.UUID | None = None,
) -> DirectReceipt:
    """Cancel by reversing the receipt's journal; nothing is deleted. The
    reversal is dated today, or on the receipt's own date if that is later,
    and the posting service refuses it in a closed period."""
    if receipt.cancelled_at is not None:
        raise ValueError("this receipt has already been cancelled")
    if not reason.strip():
        raise ValueError("a reason is required to cancel a receipt")
    reversal = reverse_journal(
        db,
        org_id=receipt.org_id,
        journal_id=receipt.journal_entry_id,
        reversal_date=max(today_lagos(), receipt.receipt_date),
        reason=reason.strip(),
        actor_account_id=actor_account_id,
        line_description=f"cancellation of direct receipt: {receipt.category}",
    )
    receipt.cancelled_at = datetime.now(UTC)
    receipt.cancelled_by = actor_account_id
    receipt.cancellation_reason = reason.strip()
    receipt.reversal_journal_entry_id = reversal.id
    db.add(receipt)
    db.flush()
    return receipt


def list_direct_receipts(db: Session, *, org_id: uuid.UUID) -> list[DirectReceipt]:
    return list(
        db.scalars(
            select(DirectReceipt)
            .where(DirectReceipt.org_id == org_id)
            .order_by(DirectReceipt.receipt_date.desc(), DirectReceipt.created_at.desc())
        )
    )
