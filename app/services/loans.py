import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.domain.payroll.frequency import periods_per_year
from app.domain.payroll.loans import (
    apply_flat_interest_minor,
    check_loan_eligibility,
    compute_equal_installments,
)
from app.models.employee import Employee
from app.models.journal_entry import JournalSourceType
from app.models.loan import Loan, LoanStatus
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.payroll import active_loan
from app.services.posting import post_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code
    apply_flat_interest_minor,
    check_loan_eligibility,
    compute_equal_installments,
)
from app.models.employee import Employee
from app.models.loan import Loan, LoanStatus
from app.services.payroll import active_loan


class ActiveLoanExistsError(Exception):
    """Raised when an employee already has an active or pending loan."""


def request_loan(
    db: Session,
    *,
    org_id: uuid.UUID,
    employee: Employee,
    principal_minor: int,
    num_installments: int,
    start_date: date,
    interest_rate_bps: int = 0,
    requires_approval: bool = False,
) -> Loan:
    existing_loan = db.scalar(
        select(Loan.id).where(
            Loan.employee_id == employee.id,
            Loan.status.in_([LoanStatus.ACTIVE, LoanStatus.PENDING]),
        )
    )
    if existing_loan is not None or active_loan(db, employee.id) is not None:
        raise ActiveLoanExistsError("employee already has an active or pending loan")

    period_pay_minor = employee.basic_minor + employee.housing_minor + employee.transport_minor
    monthly_pay_minor = period_pay_minor * periods_per_year(employee.pay_frequency) // 12
    check_loan_eligibility(
        hire_date=employee.date_of_joining,
        start_date=start_date,
        principal_minor=principal_minor,
        monthly_pay_minor=monthly_pay_minor,
    )

    total_repayable_minor = apply_flat_interest_minor(principal_minor, interest_rate_bps)
    installment_minor = compute_equal_installments(total_repayable_minor, num_installments)[0]

    loan = Loan(
        org_id=org_id,
        employee_id=employee.id,
        principal_minor=principal_minor,
        interest_rate_bps=interest_rate_bps,
        total_repayable_minor=total_repayable_minor,
        num_installments=num_installments,
        installment_minor=installment_minor,
        start_date=start_date,
        status=LoanStatus.PENDING if requires_approval else LoanStatus.ACTIVE,
    )
    db.add(loan)
    db.flush()
    return loan


def cancel_loan(db: Session, loan: Loan) -> Loan:
    if loan.status != LoanStatus.ACTIVE:
        raise ValueError(f"loan is {loan.status.value}, not active")
    loan.status = LoanStatus.CANCELLED
    db.add(loan)
    return loan
