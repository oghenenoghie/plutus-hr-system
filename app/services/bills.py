import uuid
from datetime import UTC, date, datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.compliance.models import RuleVersion
from app.domain.accounting.posting_rules import PostingLine
from app.domain.accounting.tax_codes import RateStatus, TaxKind, resolve_rate
from app.domain.accounting.vat import VatTreatment, compute_vat, resolve_vat
from app.domain.inventory.accounting import bill_legs
from app.domain.payroll.wht import compute_wht
from app.models.bill import Bill, BillPayment, BillStatus
from app.models.chart_account import AccountType, ChartAccount
from app.models.department import Department
from app.models.journal_entry import JournalEntry, JournalSourceType
from app.models.ledger import LedgerEntry
from app.models.tax_code import TaxCode
from app.services.accounting_categories import validate_category_for_document
from app.services.inventory_accounting import billable_receipt
from app.services.jurisdiction import organisation_country
from app.services.posting import lagos_date, post_journal, reverse_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


def _expense_account_or_raise(db: Session, *, org_id: uuid.UUID, code: str) -> ChartAccount:
    account = db.scalar(
        select(ChartAccount).where(ChartAccount.org_id == org_id, ChartAccount.code == code)
    )
    if account is None or account.type != AccountType.EXPENSE:
        raise ValueError(f"{code!r} is not a known expense account")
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


def register_bill(
    db: Session,
    *,
    org_id: uuid.UUID,
    vendor_id: uuid.UUID,
    bill_number: str,
    bill_date: date,
    due_date: date,
    expense_account_code: str,
    amount_minor: int,
    vat_treatment: VatTreatment | None = None,
    vat_rate_name: str | None = None,
    vat_rate_ppm: int | None = None,
    vat_tax_code_id: uuid.UUID | None = None,
    wht_tax_code_id: uuid.UUID | None = None,
    vat_minor: int = 0,
    wht_category: str | None = None,
    description: str | None = None,
    goods_receipt_id: uuid.UUID | None = None,
    accounting_category_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
) -> Bill:
    """A draft bill. With a VAT treatment, the VAT is worked out from the
    rate it gives (the country's standard rate on the bill date, exempt,
    zero-rated, or a rate the user names) as on an invoice; without one, the
    bill carries vat_minor as entered."""
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")
    if vat_minor < 0:
        raise ValueError("vat_minor cannot be negative")
    if due_date < bill_date:
        raise ValueError("due_date cannot be before bill_date")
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
            on=bill_date,
        )
        if vat_code.treatment not in {"standard", "zero_rated", "exempt"}:
            raise ValueError("this VAT treatment isn't supported on bills yet")
        vat_treatment = VatTreatment(vat_code.treatment)
        rate_name = vat_code.name[:64]
        worked_out = compute_vat(amount_minor, rate_ppm)
        if vat_minor and vat_minor != worked_out:
            raise ValueError("the VAT entered doesn't match the selected tax code")
        vat_minor = worked_out
    else:
        rate_name, rate_ppm = resolve_vat(
            treatment=vat_treatment,
            country_code=organisation_country(db, org_id),
            issue_date=bill_date,
            rate_name=vat_rate_name,
            rate_ppm=vat_rate_ppm,
        )
        if vat_treatment is not None:
            worked_out = compute_vat(amount_minor, rate_ppm)
            if vat_minor and vat_minor != worked_out:
                raise ValueError(
                    "the VAT entered doesn't match the rate chosen; "
                    "leave it out and it is worked out from the rate"
                )
            vat_minor = worked_out

    if wht_tax_code_id is not None:
        if wht_category is not None:
            raise ValueError("choose a withholding-tax code or a manual WHT category, not both")
        wht_code, _ = _tax_code_rate(
            db,
            org_id=org_id,
            tax_code_id=wht_tax_code_id,
            expected_kind=TaxKind.WHT,
            on=bill_date,
        )
        wht_category = wht_code.rule_category
    _expense_account_or_raise(db, org_id=org_id, code=expense_account_code)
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
            category_type="expenditure",
            account_code=expense_account_code,
        )
    if goods_receipt_id is not None:
        # D2: checked again at approval, which is when the accrual clears.
        billable_receipt(db, org_id=org_id, receipt_id=goods_receipt_id, vendor_id=vendor_id)

    bill = Bill(
        org_id=org_id,
        vendor_id=vendor_id,
        bill_number=bill_number,
        bill_date=bill_date,
        due_date=due_date,
        expense_account_code=expense_account_code,
        accounting_category_id=accounting_category_id,
        department_id=department.id if department else None,
        amount_minor=amount_minor,
        vat_tax_code_id=vat_tax_code_id,
        wht_tax_code_id=wht_tax_code_id,
        vat_treatment=vat_treatment.value if vat_treatment is not None else None,
        vat_rate_name=rate_name,
        vat_rate_ppm=rate_ppm,
        vat_minor=vat_minor,
        wht_category=wht_category,
        description=description,
        goods_receipt_id=goods_receipt_id,
    )
    db.add(bill)
    db.flush()
    return bill


def approve_bill(
    db: Session,
    bill: Bill,
    *,
    rules: RuleVersion | None = None,
    actor_account_id: uuid.UUID | None = None,
) -> Bill:
    if bill.status != BillStatus.DRAFT:
        raise ValueError(f"only a draft bill can be approved (this bill is {bill.status.value})")
    if bill.wht_category is not None and rules is None:
        raise ValueError("rules is required to approve a bill with a wht_category")

    wht_amount_minor = (
        compute_wht(bill.amount_minor, bill.wht_category, rules.wht)
        if bill.wht_category is not None and rules is not None
        else 0
    )

    # D2: a bill for a goods receipt clears what the receipt accrued to
    # goods-received-not-invoiced; only the rest of the amount is expensed.
    grni_cleared_minor = 0
    if bill.goods_receipt_id is not None:
        _, grni_cleared_minor = billable_receipt(
            db,
            org_id=bill.org_id,
            receipt_id=bill.goods_receipt_id,
            vendor_id=bill.vendor_id,
            bill_id=bill.id,
        )
    lines = [
        PostingLine(
            account=resolve_default_posting_code(db, org_id=bill.org_id, default_code=leg.account),
            debit_minor=max(0, leg.amount_minor),
            credit_minor=max(0, -leg.amount_minor),
            department_id=(
                bill.department_id if leg.account == bill.expense_account_code else None
            ),
        )
        for leg in bill_legs(
            amount_minor=bill.amount_minor,
            vat_minor=bill.vat_minor,
            wht_minor=wht_amount_minor,
            expense_account=bill.expense_account_code,
            grni_cleared_minor=grni_cleared_minor,
        )
    ]
    post_journal(
        db,
        org_id=bill.org_id,
        entry_date=bill.bill_date,
        source_type=JournalSourceType.BILL,
        source_id=bill.id,
        source_event="bill.approved",
        description=f"Bill {bill.bill_number} approved",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    bill.wht_amount_minor = wht_amount_minor
    bill.status = BillStatus.APPROVED
    db.add(bill)
    db.flush()
    return bill


def pay_bill(
    db: Session,
    bill: Bill,
    *,
    amount_minor: int | None = None,
    cash_account_code: str = "cash",
    payment_date: date | None = None,
    actor_account_id: uuid.UUID | None = None,
) -> Bill:
    if bill.status not in (BillStatus.APPROVED, BillStatus.PARTIALLY_PAID):
        raise ValueError("only an approved or partially paid bill can receive a payment")
    locked_bill = db.scalar(select(Bill).where(Bill.id == bill.id).with_for_update())
    if locked_bill is None:
        raise ValueError("bill not found")
    bill = locked_bill
    outstanding = bill.outstanding_minor
    amount = outstanding if amount_minor is None else amount_minor
    if amount <= 0:
        raise ValueError("payment amount must be greater than zero")
    if amount > outstanding:
        raise ValueError(f"payment exceeds the outstanding balance of {outstanding} minor units")

    resolved_cash_account_code = resolve_default_posting_code(
        db, org_id=bill.org_id, default_code=cash_account_code
    )
    payment_date = payment_date or today_lagos()
    payment_id = uuid.uuid4()
    journal = post_journal(
        db,
        org_id=bill.org_id,
        entry_date=payment_date,
        source_type=JournalSourceType.VENDOR_PAYMENT,
        source_id=payment_id,
        source_event="bill.payment",
        description=f"Bill {bill.bill_number} payment",
        actor_account_id=actor_account_id,
        lines=[
            PostingLine(
                resolve_default_posting_code(
                    db, org_id=bill.org_id, default_code="accounts_payable"
                ),
                debit_minor=amount,
            ),
            PostingLine(resolved_cash_account_code, credit_minor=amount),
        ],
    )
    payment = BillPayment(
        id=payment_id,
        org_id=bill.org_id,
        bill_id=bill.id,
        amount_minor=amount,
        payment_date=payment_date,
        cash_account_code=resolved_cash_account_code,
        journal_entry_id=journal.id,
    )
    db.add(payment)
    bill.paid_minor += amount
    bill.status = (
        BillStatus.PAID if bill.paid_minor == bill.net_payable_minor else BillStatus.PARTIALLY_PAID
    )
    bill.paid_at = datetime.now(UTC) if bill.status == BillStatus.PAID else None
    db.add(bill)
    db.flush()
    return bill


def bill_balance(db: Session, bill: Bill, *, as_of: date | None = None) -> tuple[int, int]:
    """(paid_minor, outstanding_minor) on a bill as at `as_of`, or now when
    as_of is None. Paid is every payment dated on or before as_of less every
    reversal dated on or before as_of (a reversal row repeats the amount of
    the payment it cancels). Outstanding is what is still owed on the net
    payable: amount + VAT - WHT.

    Bills paid before bill_payments existed have paid_minor set by that
    migration but no payment rows. That remainder is counted as paid on the
    date in bill.paid_at, so those bills don't reappear as owed."""
    signed_amount = case(
        (BillPayment.reversal_of_id.is_(None), BillPayment.amount_minor),
        else_=-BillPayment.amount_minor,
    )
    recorded = select(func.coalesce(func.sum(signed_amount), 0)).where(
        BillPayment.org_id == bill.org_id, BillPayment.bill_id == bill.id
    )
    recorded_total = int(db.scalar(recorded) or 0)
    legacy_paid = max(0, bill.paid_minor - recorded_total)
    if as_of is None:
        paid = recorded_total + legacy_paid
    else:
        paid = int(db.scalar(recorded.where(BillPayment.payment_date <= as_of)) or 0)
        if legacy_paid and (bill.paid_at is None or lagos_date(bill.paid_at) <= as_of):
            paid += legacy_paid
    return paid, max(0, bill.net_payable_minor - paid)


def reverse_bill_payment(
    db: Session,
    bill: Bill,
    payment: BillPayment,
    *,
    reason: str,
    actor_account_id: uuid.UUID | None = None,
) -> Bill:
    if payment.bill_id != bill.id or payment.reversal_of_id is not None:
        raise ValueError("the selected payment does not belong to this bill")
    locked_bill = db.scalar(select(Bill).where(Bill.id == bill.id).with_for_update())
    if locked_bill is None or payment.amount_minor > locked_bill.paid_minor:
        raise ValueError("payment reversal exceeds the bill's recorded paid balance")
    bill = locked_bill
    if bill.status == BillStatus.VOID:
        raise ValueError("payments on a void bill cannot be reversed")
    if db.scalar(select(BillPayment.id).where(BillPayment.reversal_of_id == payment.id)):
        raise ValueError("this bill payment has already been reversed")
    reversal = reverse_journal(
        db,
        org_id=bill.org_id,
        journal_id=payment.journal_entry_id,
        reversal_date=today_lagos(),
        reason=reason,
        actor_account_id=actor_account_id,
    )
    db.add(
        BillPayment(
            org_id=bill.org_id,
            bill_id=bill.id,
            amount_minor=payment.amount_minor,
            payment_date=today_lagos(),
            cash_account_code=payment.cash_account_code,
            journal_entry_id=reversal.id,
            reversal_of_id=payment.id,
            reason=reason.strip(),
        )
    )
    bill.paid_minor -= payment.amount_minor
    bill.status = BillStatus.APPROVED if bill.paid_minor == 0 else BillStatus.PARTIALLY_PAID
    bill.paid_at = None
    db.add(bill)
    db.flush()
    return bill


def void_bill(db: Session, bill: Bill, *, actor_account_id: uuid.UUID | None = None) -> Bill:
    if bill.status == BillStatus.DRAFT:
        bill.status = BillStatus.VOID
        db.add(bill)
        db.flush()
        return bill
    if bill.status in (BillStatus.PARTIALLY_PAID, BillStatus.PAID):
        # Reverse every still-active payment first. The original payment
        # journals and their compensating entries remain immutable in the
        # audit trail; only then can the bill approval journal be reversed.
        original_payments = list(
            db.scalars(
                select(BillPayment)
                .where(BillPayment.bill_id == bill.id, BillPayment.reversal_of_id.is_(None))
                .order_by(BillPayment.created_at.desc(), BillPayment.id.desc())
            )
        )
        for payment in original_payments:
            already_reversed = db.scalar(
                select(BillPayment.id).where(BillPayment.reversal_of_id == payment.id)
            )
            if already_reversed is None:
                reverse_bill_payment(
                    db,
                    bill,
                    payment,
                    reason=f"Cancellation of vendor bill {bill.bill_number}",
                    actor_account_id=actor_account_id,
                )
        if bill.paid_minor != 0:
            raise ValueError(
                "the bill's recorded payment balance could not be fully reversed; "
                "review its payment history before cancelling"
            )
    if bill.status != BillStatus.APPROVED:
        raise ValueError(
            f"only a draft, approved, partially paid or paid bill can be voided "
            f"(this bill is {bill.status.value})"
        )
    approval_description = f"Bill {bill.bill_number} approved"
    journal_id = db.scalar(
        select(JournalEntry.id).where(
            JournalEntry.org_id == bill.org_id,
            JournalEntry.source_type == JournalSourceType.BILL,
            JournalEntry.source_id == bill.id,
            JournalEntry.source_event == "bill.approved",
        )
    )
    if journal_id is None:
        journal_ids = set(
            db.scalars(
                select(LedgerEntry.journal_entry_id).where(
                    LedgerEntry.org_id == bill.org_id,
                    LedgerEntry.description == approval_description,
                )
            )
        )
        if len(journal_ids) != 1:
            raise ValueError(
                "the approved bill's original journal could not be identified uniquely"
            )
        journal_id = next(iter(journal_ids))
    reverse_journal(
        db,
        org_id=bill.org_id,
        journal_id=journal_id,
        reversal_date=today_lagos(),
        reason=f"Approved vendor bill {bill.bill_number} cancelled",
        actor_account_id=actor_account_id,
    )
    bill.status = BillStatus.VOID
    db.add(bill)
    db.flush()
    return bill
