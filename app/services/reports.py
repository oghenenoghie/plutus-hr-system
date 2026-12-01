import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.aging import AgingBucket, bucket_for
from app.models.bill import Bill, BillStatus
from app.models.credit_note import CreditNote
from app.models.customer import Customer
from app.models.department import Department
from app.models.employee import Employee
from app.models.invoice import Invoice, InvoiceStatus
from app.models.journal_entry import JournalEntry
from app.models.pay_run import PayRun, PayRunStatus
from app.models.payslip import Payslip
from app.models.vendor import Vendor
from app.services.customer_invoice_payments import invoice_balance, invoice_receipts


@dataclass(frozen=True)
class PayrollCostLine:
    """One (locked pay run, department) cell of the cross-run cost report.
    department_id/department_name are None for employees not assigned to
    any department — grouped together rather than dropped, since that
    headcount is still real payroll cost."""

    pay_run_id: uuid.UUID
    period_start: date
    period_end: date
    department_id: uuid.UUID | None
    department_name: str | None
    employee_count: int
    gross_minor: int
    employer_cost_minor: int
    net_minor: int


def payroll_cost_by_department(
    db: Session,
    org_id: uuid.UUID,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[PayrollCostLine]:
    """Payroll cost trended across every locked pay run, broken down by
    department — hr-payroll's cross-run department cost-centre report.
    Only LOCKED runs count: a draft/validated run's figures aren't final
    yet, and a reversed run's are void (same reasoning as
    cumulative_totals_before excluding both).
    """
    query = (
        select(
            PayRun.id,
            PayRun.period_start,
            PayRun.period_end,
            Employee.department_id,
            Department.name,
            func.count(Payslip.id),
            func.coalesce(func.sum(Payslip.gross_minor), 0),
            func.coalesce(func.sum(Payslip.gross_minor + Payslip.pension_employer_minor), 0),
            func.coalesce(func.sum(Payslip.net_minor), 0),
        )
        .select_from(Payslip)
        .join(PayRun, Payslip.pay_run_id == PayRun.id)
        .join(Employee, Payslip.employee_id == Employee.id)
        .outerjoin(Department, Employee.department_id == Department.id)
        .where(PayRun.org_id == org_id, PayRun.status == PayRunStatus.LOCKED)
        .group_by(
            PayRun.id,
            PayRun.period_start,
            PayRun.period_end,
            Employee.department_id,
            Department.name,
        )
        .order_by(PayRun.period_end, Department.name)
    )
    if from_date is not None:
        query = query.where(PayRun.period_end >= from_date)
    if to_date is not None:
        query = query.where(PayRun.period_end <= to_date)

    return [
        PayrollCostLine(
            pay_run_id=pay_run_id,
            period_start=period_start,
            period_end=period_end,
            department_id=department_id,
            department_name=department_name,
            employee_count=employee_count,
            gross_minor=int(gross_minor),
            employer_cost_minor=int(employer_cost_minor),
            net_minor=int(net_minor),
        )
        for (
            pay_run_id,
            period_start,
            period_end,
            department_id,
            department_name,
            employee_count,
            gross_minor,
            employer_cost_minor,
            net_minor,
        ) in db.execute(query).all()
    ]


@dataclass(frozen=True)
class AgingLine:
    """One open bill or invoice as of the report date, with the aging
    bucket it falls into. Only APPROVED bills / SENT invoices count as
    "open" — a DRAFT hasn't posted a payable/receivable yet, and PAID/VOID
    are closed, so there's nothing left to age."""

    entity_id: uuid.UUID
    counterparty_name: str
    reference_number: str
    due_date: date
    amount_minor: int
    bucket: AgingBucket


def ap_aging_report(db: Session, org_id: uuid.UUID, *, as_of: date) -> list[AgingLine]:
    rows = db.execute(
        select(Bill.id, Vendor.name, Bill.bill_number, Bill.due_date, Bill.amount_minor)
        .join(Vendor, Bill.vendor_id == Vendor.id)
        .where(Bill.org_id == org_id, Bill.status == BillStatus.APPROVED)
        .order_by(Bill.due_date)
    ).all()
    return [
        AgingLine(
            entity_id=bill_id,
            counterparty_name=vendor_name,
            reference_number=bill_number,
            due_date=due_date,
            amount_minor=amount_minor,
            bucket=bucket_for(due_date, as_of),
        )
        for bill_id, vendor_name, bill_number, due_date, amount_minor in rows
    ]


def ar_aging_report(db: Session, org_id: uuid.UUID, *, as_of: date) -> list[AgingLine]:
    """Only SENT invoices are open to begin with (same reasoning as
    ap_aging_report); of those, any amount already returned to the
    customer via a CreditNote no longer counts as outstanding, and an
    invoice fully credited drops out of the report entirely."""
    rows = db.execute(
        select(Invoice, Customer.name)
        .join(Customer, Invoice.customer_id == Customer.id)
        .where(
            Invoice.org_id == org_id,
            Invoice.status.in_((InvoiceStatus.SENT, InvoiceStatus.PAID)),
        )
        .order_by(Invoice.due_date)
    ).all()
    lines = []
    for invoice, customer_name in rows:
        _, remaining = invoice_balance(db, invoice, as_of=as_of)
        if remaining <= 0:
            continue
        lines.append(
            AgingLine(
                entity_id=invoice.id,
                counterparty_name=customer_name,
                reference_number=invoice.invoice_number,
                due_date=invoice.due_date,
                amount_minor=remaining,
                bucket=bucket_for(invoice.due_date, as_of),
            )
        )
    return lines


@dataclass(frozen=True)
class VendorStatementLine:
    """One bill on a vendor's statement, in bill_date order, with the
    running balance still owed to them after this bill. Since Bill has no
    separate partial-payment records — approval posts the full amount as
    payable, payment clears the full amount at once — "still owed" per
    line is simply the cumulative amount_minor of every bill up to and
    including this one that is currently APPROVED (posted, not yet paid);
    a PAID bill contributes nothing to the running balance and a DRAFT/
    VOID bill never posted a payable to begin with.
    """

    bill_id: uuid.UUID
    bill_number: str
    bill_date: date
    amount_minor: int
    status: BillStatus
    running_balance_minor: int


def vendor_statement(
    db: Session,
    org_id: uuid.UUID,
    vendor_id: uuid.UUID,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[VendorStatementLine]:
    query = (
        select(Bill.id, Bill.bill_number, Bill.bill_date, Bill.amount_minor, Bill.status)
        .where(Bill.org_id == org_id, Bill.vendor_id == vendor_id)
        .order_by(Bill.bill_date, Bill.bill_number)
    )
    if from_date is not None:
        query = query.where(Bill.bill_date >= from_date)
    if to_date is not None:
        query = query.where(Bill.bill_date <= to_date)

    lines = []
    running_balance = 0
    for bill_id, bill_number, bill_date, amount_minor, bill_status in db.execute(query).all():
        if bill_status == BillStatus.APPROVED:
            running_balance += amount_minor
        lines.append(
            VendorStatementLine(
                bill_id=bill_id,
                bill_number=bill_number,
                bill_date=bill_date,
                amount_minor=amount_minor,
                status=bill_status,
                running_balance_minor=running_balance,
            )
        )
    return lines


@dataclass(frozen=True)
class CustomerStatementTransaction:
    transaction_type: str
    transaction_date: date
    reference: str
    description: str
    debit_minor: int
    credit_minor: int
    balance_minor: int


@dataclass(frozen=True)
class CustomerStatementLine:
    """The AR counterpart to VendorStatementLine: one invoice on a
    customer's statement, in issue_date order, with the running balance
    still owed by them after this invoice. A SENT invoice posts the full
    amount as receivable; any amount already returned via a CreditNote
    (same accounting event ar_aging_report nets out) reduces what it
    contributes. A PAID invoice contributes nothing (cleared) and a
    DRAFT/VOID one never posted a receivable to begin with."""

    invoice_id: uuid.UUID
    invoice_number: str
    issue_date: date
    amount_minor: int
    amount_received_minor: int
    balance_due_minor: int
    status: InvoiceStatus
    running_balance_minor: int
    transactions: list[CustomerStatementTransaction]


def _customer_invoice_transactions(
    db: Session,
    invoice: Invoice,
    *,
    from_date: date | None,
    to_date: date | None,
) -> list[CustomerStatementTransaction]:
    events: list[tuple[date, int, CustomerStatementTransaction]] = []

    if (from_date is None or invoice.issue_date >= from_date) and (
        to_date is None or invoice.issue_date <= to_date
    ):
        events.append(
            (
                invoice.issue_date,
                0,
                CustomerStatementTransaction(
                    transaction_type="invoice",
                    transaction_date=invoice.issue_date,
                    reference=invoice.invoice_number,
                    description=f"Invoice {invoice.invoice_number}",
                    debit_minor=invoice.total_minor,
                    credit_minor=0,
                    balance_minor=0,
                ),
            )
        )

    credit_query = select(CreditNote).where(CreditNote.invoice_id == invoice.id)
    if to_date is not None:
        credit_query = credit_query.where(CreditNote.issue_date <= to_date)
    credit_notes = db.scalars(
        credit_query.order_by(CreditNote.issue_date, CreditNote.created_at)
    )
    for credit in credit_notes:
        if from_date is not None and credit.issue_date < from_date:
            continue
        events.append(
            (
                credit.issue_date,
                1,
                CustomerStatementTransaction(
                    transaction_type="credit_note",
                    transaction_date=credit.issue_date,
                    reference=credit.credit_note_number,
                    description=credit.reason,
                    debit_minor=0,
                    credit_minor=credit.amount_minor,
                    balance_minor=0,
                ),
            )
        )

    for receipt in invoice_receipts(db, invoice, through_date=to_date):
        if from_date is None or receipt["payment_date"] >= from_date:
            events.append(
                (
                    receipt["payment_date"],
                    2,
                    CustomerStatementTransaction(
                        transaction_type="receipt",
                        transaction_date=receipt["payment_date"],
                        reference=str(receipt["id"]),
                        description=receipt["description"],
                        debit_minor=0,
                        credit_minor=receipt["amount_minor"],
                        balance_minor=0,
                    ),
                )
            )
        if receipt["reversed"] and receipt["reversal_id"] is not None:
            reversal = db.get(JournalEntry, receipt["reversal_id"])
            if reversal is not None and (
                from_date is None or reversal.entry_date >= from_date
            ):
                events.append(
                    (
                        reversal.entry_date,
                        3,
                        CustomerStatementTransaction(
                            transaction_type="receipt_reversal",
                            transaction_date=reversal.entry_date,
                            reference=str(reversal.id),
                            description=reversal.description,
                            debit_minor=receipt["amount_minor"],
                            credit_minor=0,
                            balance_minor=0,
                        ),
                    )
                )

    events.sort(key=lambda item: (item[0], item[1], item[2].reference))
    balance = 0
    transactions: list[CustomerStatementTransaction] = []
    for _event_date, _order, event in events:
        balance += event.debit_minor - event.credit_minor
        transactions.append(
            CustomerStatementTransaction(
                transaction_type=event.transaction_type,
                transaction_date=event.transaction_date,
                reference=event.reference,
                description=event.description,
                debit_minor=event.debit_minor,
                credit_minor=event.credit_minor,
                balance_minor=balance,
            )
        )
    return transactions


def customer_statement(
    db: Session,
    org_id: uuid.UUID,
    customer_id: uuid.UUID,
    *,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[CustomerStatementLine]:

    query = (
        select(
            Invoice.id,
            Invoice.invoice_number,
            Invoice.issue_date,
            Invoice.total_minor,
            Invoice.status,
        )
        .where(Invoice.org_id == org_id, Invoice.customer_id == customer_id)
        .order_by(Invoice.issue_date, Invoice.invoice_number)
    )
    if from_date is not None:
        query = query.where(Invoice.issue_date >= from_date)
    if to_date is not None:
        query = query.where(Invoice.issue_date <= to_date)

    lines = []
    running_balance = 0
    for invoice_id, invoice_number, issue_date, amount_minor, invoice_status in db.execute(
        query
    ).all():
        invoice = db.get(Invoice, invoice_id)
        if invoice is None:
            continue
        received, balance_due = (
            invoice_balance(db, invoice, as_of=to_date)
            if invoice_status in (InvoiceStatus.SENT, InvoiceStatus.PAID)
            else (0, 0)
        )
        running_balance += balance_due
        lines.append(
            CustomerStatementLine(
                invoice_id=invoice_id,
                invoice_number=invoice_number,
                issue_date=issue_date,
                amount_minor=amount_minor,
                amount_received_minor=received,
                balance_due_minor=balance_due,
                status=invoice_status,
                running_balance_minor=running_balance,
                transactions=_customer_invoice_transactions(
                    db, invoice, from_date=from_date, to_date=to_date
                ),
            )
        )
    return lines
