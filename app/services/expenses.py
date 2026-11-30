import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.expense import Expense, ExpensePaymentMethod, ExpensePolicyLimit, ExpenseStatus
from app.models.journal_entry import JournalSourceType
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.posting import post_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


class ExpensePolicyLimitExceededError(ValueError):
    """Raised when a claim's amount exceeds its category's configured
    policy limit — always a 400, never a 500."""


def _policy_limit_for_category(
    db: Session, *, org_id: uuid.UUID, category: str
) -> ExpensePolicyLimit | None:
    return db.scalar(
        select(ExpensePolicyLimit).where(
            ExpensePolicyLimit.org_id == org_id, ExpensePolicyLimit.category == category
        )
    )


def submit_expense(
    db: Session,
    *,
    org_id: uuid.UUID,
    employee_id: uuid.UUID,
    category: str,
    description: str,
    amount_minor: int,
    expense_date: date,
    receipt_url: str | None = None,
    payment_method: ExpensePaymentMethod = ExpensePaymentMethod.REIMBURSEMENT,
) -> Expense:
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")

    limit = _policy_limit_for_category(db, org_id=org_id, category=category)
    if limit is not None and amount_minor > limit.max_amount_minor:
        raise ExpensePolicyLimitExceededError(
            f"{category} claims are capped at {limit.max_amount_minor} minor units by policy"
        )

    expense = Expense(
        org_id=org_id,
        employee_id=employee_id,
        category=category,
        description=description,
        amount_minor=amount_minor,
        expense_date=expense_date,
        receipt_url=receipt_url,
        payment_method=payment_method,
    )
    db.add(expense)
    db.flush()
    return expense


def decide_expense(
    db: Session,
    expense: Expense,
    *,
    approve: bool,
    actor_account_id: uuid.UUID | None = None,
) -> Expense:
    if expense.status != ExpenseStatus.PENDING:
        raise ValueError(f"expense is {expense.status.value}, not pending")

    if approve:
        seed_default_chart_of_accounts(db, org_id=expense.org_id)
        expense_code = resolve_default_posting_code(
            db, org_id=expense.org_id, default_code="employee_expense"
        )
        payable_code = resolve_default_posting_code(
            db, org_id=expense.org_id, default_code="employee_reimbursements_payable"
        )
        description = f"Employee expense claim: {expense.category} — {expense.description}"
        post_journal(
            db,
            org_id=expense.org_id,
            entry_date=expense.expense_date,
            source_type=JournalSourceType.EXPENSE_CLAIM,
            source_id=expense.id,
            source_event="expense.approved",
            description=description,
            actor_account_id=actor_account_id,
            lines=[
                PostingLine(expense_code, debit_minor=expense.amount_minor),
                PostingLine(payable_code, credit_minor=expense.amount_minor),
            ],
        )

    expense.status = ExpenseStatus.APPROVED if approve else ExpenseStatus.REJECTED
    expense.decided_at = datetime.now(UTC)
    db.add(expense)
    return expense


def mark_expense_reimbursed(
    db: Session,
    expense: Expense,
    *,
    actor_account_id: uuid.UUID | None = None,
) -> Expense:
    """Clear the approved reimbursement liability when cash actually leaves."""
    if expense.status != ExpenseStatus.APPROVED:
        raise ValueError(f"expense is {expense.status.value}, not approved")

    seed_default_chart_of_accounts(db, org_id=expense.org_id)
    payable_code = resolve_default_posting_code(
        db, org_id=expense.org_id, default_code="employee_reimbursements_payable"
    )
    cash_code = resolve_default_posting_code(
        db, org_id=expense.org_id, default_code="cash"
    )
    post_journal(
        db,
        org_id=expense.org_id,
        entry_date=today_lagos(),
        source_type=JournalSourceType.EXPENSE_REIMBURSEMENT,
        source_id=expense.id,
        source_event="expense.reimbursed",
        description=f"Reimbursement paid: {expense.category} — {expense.description}",
        actor_account_id=actor_account_id,
        lines=[
            PostingLine(payable_code, debit_minor=expense.amount_minor),
            PostingLine(cash_code, credit_minor=expense.amount_minor),
        ],
    )

    expense.status = ExpenseStatus.REIMBURSED
    expense.reimbursed_at = datetime.now(UTC)
    db.add(expense)
    return expense


def set_expense_policy_limit(
    db: Session, *, org_id: uuid.UUID, category: str, max_amount_minor: int
) -> ExpensePolicyLimit:
    if max_amount_minor <= 0:
        raise ValueError("max_amount_minor must be positive")

    existing = _policy_limit_for_category(db, org_id=org_id, category=category)
    if existing is not None:
        existing.max_amount_minor = max_amount_minor
        db.add(existing)
        db.flush()
        return existing

    limit = ExpensePolicyLimit(org_id=org_id, category=category, max_amount_minor=max_amount_minor)
    db.add(limit)
    db.flush()
    return limit


def delete_expense_policy_limit(db: Session, *, org_id: uuid.UUID, category: str) -> None:
    limit = _policy_limit_for_category(db, org_id=org_id, category=category)
    if limit is None:
        raise ValueError(f"no policy limit set for category {category!r}")
    db.delete(limit)
