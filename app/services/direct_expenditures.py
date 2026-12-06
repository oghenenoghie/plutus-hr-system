import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.chart_account import AccountType, ChartAccount
from app.models.company_bank_account import CompanyBankAccount
from app.models.department import Department
from app.models.direct_expenditure import DirectExpenditure
from app.models.journal_entry import JournalSourceType
from app.services.accounting_categories import validate_category_for_document
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.posting import post_journal


def create_direct_expenditure(
    db: Session,
    *,
    org_id: uuid.UUID,
    actor_account_id: uuid.UUID,
    expense_account_id: uuid.UUID,
    accounting_category_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    payment_method: str,
    bank_account_id: uuid.UUID | None,
    category: str,
    description: str,
    payee: str | None,
    reference: str | None,
    amount_minor: int,
    expenditure_date: date,
) -> DirectExpenditure:
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")
    if not category.strip() or not description.strip():
        raise ValueError("category and description are required")
    if payment_method not in {"cash", "bank"}:
        raise ValueError("payment_method must be cash or bank")
    if payment_method == "bank" and bank_account_id is None:
        raise ValueError("select a company bank account for bank payments")
    if payment_method == "cash" and bank_account_id is not None:
        raise ValueError("cash payments must not include a bank account")

    expense_account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == expense_account_id,
            ChartAccount.org_id == org_id,
            ChartAccount.type == AccountType.EXPENSE,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if expense_account is None:
        raise ValueError("select an active posting expense account belonging to this organisation")

    if accounting_category_id is not None:
        validate_category_for_document(
            db,
            org_id=org_id,
            category_id=accounting_category_id,
            category_type="expenditure",
            account_code=expense_account.code,
        )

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

    seed_default_chart_of_accounts(db, org_id=org_id)
    bank_account = None
    if payment_method == "bank":
        bank_account = db.scalar(
            select(CompanyBankAccount).where(
                CompanyBankAccount.id == bank_account_id,
                CompanyBankAccount.org_id == org_id,
            )
        )
        if bank_account is None:
            raise ValueError("company bank account not found")
        payment_code = bank_account.chart_account_code
    else:
        payment_code = "cash"

    cash_account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.org_id == org_id,
            ChartAccount.code == payment_code,
            ChartAccount.type == AccountType.ASSET,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if cash_account is None:
        raise ValueError("the selected cash or bank ledger account is not active and postable")

    expenditure = DirectExpenditure(
        org_id=org_id,
        expense_account_id=expense_account.id,
        accounting_category_id=accounting_category_id,
        bank_account_id=bank_account.id if bank_account else None,
        department_id=department.id if department else None,
        expense_account_code=expense_account.code,
        payment_account_code=payment_code,
        payment_method=payment_method,
        category=category.strip(),
        description=description.strip(),
        payee=payee.strip() if payee else None,
        reference=reference.strip() if reference else None,
        amount_minor=amount_minor,
        expenditure_date=expenditure_date,
        created_by=actor_account_id,
    )
    db.add(expenditure)
    db.flush()
    # Submission is deliberately non-posting. The journal is created only
    # after the final approval decision.
    expenditure.status = "pending_approval"
    db.flush()
    return expenditure


def list_direct_expenditures(db: Session, *, org_id: uuid.UUID) -> list[DirectExpenditure]:
    return list(
        db.scalars(
            select(DirectExpenditure)
            .where(DirectExpenditure.org_id == org_id)
            .order_by(
                DirectExpenditure.expenditure_date.desc(), DirectExpenditure.created_at.desc()
            )
        )
    )



def approve_direct_expenditure(
    db: Session,
    *,
    expenditure: DirectExpenditure,
    org_id: uuid.UUID,
    actor_account_id: uuid.UUID,
) -> DirectExpenditure:
    """Revalidate the accounting dimensions and post once after final approval."""
    if expenditure.org_id != org_id:
        raise ValueError("direct expenditure not found")
    if expenditure.status != "pending_approval":
        raise ValueError(f"direct expenditure is {expenditure.status}, not pending approval")

    expense_account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == expenditure.expense_account_id,
            ChartAccount.org_id == org_id,
            ChartAccount.type == AccountType.EXPENSE,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if expense_account is None:
        raise ValueError("the selected expense account is no longer active and postable")

    if expenditure.accounting_category_id is not None:
        validate_category_for_document(
            db,
            org_id=org_id,
            category_id=expenditure.accounting_category_id,
            category_type="expenditure",
            account_code=expense_account.code,
        )

    payment_account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.org_id == org_id,
            ChartAccount.code == expenditure.payment_account_code,
            ChartAccount.type == AccountType.ASSET,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if payment_account is None:
        raise ValueError(
            "the selected cash or bank ledger account is no longer active and postable"
        )

    if expenditure.bank_account_id is not None:
        bank_account = db.scalar(
            select(CompanyBankAccount).where(
                CompanyBankAccount.id == expenditure.bank_account_id,
                CompanyBankAccount.org_id == org_id,
            )
        )
        if (
            bank_account is None
            or bank_account.chart_account_code != expenditure.payment_account_code
        ):
            raise ValueError("the selected company bank account is no longer valid")

    department = None
    if expenditure.department_id is not None:
        department = db.scalar(
            select(Department).where(
                Department.id == expenditure.department_id,
                Department.org_id == org_id,
            )
        )
        if department is None:
            raise ValueError("the expenditure department is no longer available")

    post_journal(
        db,
        org_id=org_id,
        entry_date=expenditure.expenditure_date,
        source_type=JournalSourceType.EXPENDITURE,
        source_id=expenditure.id,
        source_event="direct_expenditure.paid",
        reference=expenditure.reference,
        description=f"Direct expenditure: {expenditure.category} — {expenditure.description}",
        actor_account_id=actor_account_id,
        lines=[
            PostingLine(
                expense_account.code,
                debit_minor=expenditure.amount_minor,
                department_id=department.id if department else None,
            ),
            PostingLine(payment_account.code, credit_minor=expenditure.amount_minor),
        ],
    )
    expenditure.status = "approved"
    db.add(expenditure)
    db.flush()
    return expenditure
