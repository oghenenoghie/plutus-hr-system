import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.accounting_category import AccountingCategory
from app.models.chart_account import ChartAccount
from app.models.expense import Expense, ExpensePaymentMethod, ExpensePolicyLimit, ExpenseStatus
from app.models.journal_entry import JournalSourceType
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.posting import post_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


class ExpensePolicyLimitExceededError(ValueError):
    """Raised when a claim's amount exceeds its category's configured
    policy limit — always a 400, never a 500."""


def list_expense_categories(db: Session, *, org_id: uuid.UUID) -> list[AccountingCategory]:
    """The active expenditure categories a claim can be filed under."""
    return list(
        db.scalars(
            select(AccountingCategory)
            .where(
                AccountingCategory.org_id == org_id,
                AccountingCategory.category_type == "expenditure",
                AccountingCategory.is_active.is_(True),
            )
            .order_by(AccountingCategory.name)
        )
    )


def _has_expense_categories(db: Session, *, org_id: uuid.UUID) -> bool:
    """Whether the organisation has any active expenditure category. One
    that has none keeps filing claims and setting limits by free text, as
    before categories existed, so an organisation that hasn't set up its
    accounting categories can still take expense claims."""
    return (
        db.scalar(
            select(AccountingCategory.id)
            .where(
                AccountingCategory.org_id == org_id,
                AccountingCategory.category_type == "expenditure",
                AccountingCategory.is_active.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def _expenditure_category(
    db: Session, *, org_id: uuid.UUID, category_id: uuid.UUID
) -> AccountingCategory:
    category = db.scalar(
        select(AccountingCategory).where(
            AccountingCategory.id == category_id,
            AccountingCategory.org_id == org_id,
            AccountingCategory.category_type == "expenditure",
            AccountingCategory.is_active.is_(True),
        )
    )
    if category is None:
        raise ValueError("choose an active expense category from this organisation")
    return category


def _category_named(db: Session, *, org_id: uuid.UUID, name: str) -> AccountingCategory | None:
    """The active expenditure category with this name, ignoring case and
    outer spaces, or None. Names are only unique case-sensitively, so a
    name matching two categories is refused rather than guessed."""
    matches = list(
        db.scalars(
            select(AccountingCategory).where(
                AccountingCategory.org_id == org_id,
                AccountingCategory.category_type == "expenditure",
                AccountingCategory.is_active.is_(True),
                func.lower(AccountingCategory.name) == name.strip().lower(),
            )
        )
    )
    if len(matches) > 1:
        raise ValueError(
            f"more than one expense category is named {name.strip()!r}; choose the category instead"
        )
    return matches[0] if matches else None


def _no_category_named(name: str) -> ValueError:
    return ValueError(
        f"no active expense category is named {name.strip()!r}; "
        "choose one of the organisation's expense categories"
    )


def resolve_expense_category(
    db: Session,
    *,
    org_id: uuid.UUID,
    accounting_category_id: uuid.UUID | None,
    category: str | None,
) -> tuple[str, uuid.UUID | None]:
    """(category text, category id) for a new claim.

    A category id must be one of the organisation's active expenditure
    categories; the claim keeps its name as the text. Text alone (the field
    older clients send) is accepted when it names one of them, ignoring
    case. In an organisation with no expenditure categories at all, any
    text is still accepted and the claim has no category, as before."""
    if accounting_category_id is not None:
        chosen = _expenditure_category(db, org_id=org_id, category_id=accounting_category_id)
        return chosen.name, chosen.id
    text = (category or "").strip()
    if not text:
        raise ValueError("choose an expense category")
    named = _category_named(db, org_id=org_id, name=text)
    if named is not None:
        return named.name, named.id
    if _has_expense_categories(db, org_id=org_id):
        raise _no_category_named(text)
    return text, None


def _limit_linked_to(
    db: Session, *, org_id: uuid.UUID, category_id: uuid.UUID
) -> ExpensePolicyLimit | None:
    return db.scalar(
        select(ExpensePolicyLimit).where(
            ExpensePolicyLimit.org_id == org_id,
            ExpensePolicyLimit.accounting_category_id == category_id,
        )
    )


def _limit_with_text(db: Session, *, org_id: uuid.UUID, text: str) -> ExpensePolicyLimit | None:
    return db.scalar(
        select(ExpensePolicyLimit).where(
            ExpensePolicyLimit.org_id == org_id, ExpensePolicyLimit.category == text
        )
    )


def _policy_limit_for_claim(
    db: Session, *, org_id: uuid.UUID, category_id: uuid.UUID | None, category: str
) -> ExpensePolicyLimit | None:
    """A claim filed under a category is capped by that category's limit,
    or else by an unlinked limit with exactly its text (one the migration
    could not link). A claim with no category is capped by the limit with
    exactly its text, as every claim was before categories existed."""
    if category_id is None:
        return _limit_with_text(db, org_id=org_id, text=category)
    linked = _limit_linked_to(db, org_id=org_id, category_id=category_id)
    if linked is not None:
        return linked
    unlinked = _limit_with_text(db, org_id=org_id, text=category)
    if unlinked is not None and unlinked.accounting_category_id is None:
        return unlinked
    return None


def submit_expense(
    db: Session,
    *,
    org_id: uuid.UUID,
    employee_id: uuid.UUID,
    description: str,
    amount_minor: int,
    expense_date: date,
    category: str | None = None,
    accounting_category_id: uuid.UUID | None = None,
    receipt_url: str | None = None,
    payment_method: ExpensePaymentMethod = ExpensePaymentMethod.REIMBURSEMENT,
) -> Expense:
    if amount_minor <= 0:
        raise ValueError("amount_minor must be positive")

    category_text, category_id = resolve_expense_category(
        db, org_id=org_id, accounting_category_id=accounting_category_id, category=category
    )
    limit = _policy_limit_for_claim(
        db, org_id=org_id, category_id=category_id, category=category_text
    )
    if limit is not None and amount_minor > limit.max_amount_minor:
        raise ExpensePolicyLimitExceededError(
            f"{category_text} claims are capped at {limit.max_amount_minor} minor units by policy"
        )

    expense = Expense(
        org_id=org_id,
        employee_id=employee_id,
        category=category_text,
        accounting_category_id=category_id,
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
        expense_code = _claim_expense_account_code(db, expense)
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


def _claim_expense_account_code(db: Session, expense: Expense) -> str:
    """The expense account an approved claim is charged to: its category's
    mapped account, or the default employee expense account for a claim
    with no category."""
    if expense.accounting_category_id is None:
        return resolve_default_posting_code(
            db, org_id=expense.org_id, default_code="employee_expense"
        )
    account = db.scalar(
        select(ChartAccount)
        .join(AccountingCategory, AccountingCategory.chart_account_id == ChartAccount.id)
        .where(
            AccountingCategory.id == expense.accounting_category_id,
            AccountingCategory.org_id == expense.org_id,
        )
    )
    if account is None or not account.is_active or not account.is_posting:
        raise ValueError(
            "the claim's expense category is mapped to an account that is not active and "
            "postable; map the category to a posting account before approving"
        )
    return account.code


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
    cash_code = resolve_default_posting_code(db, org_id=expense.org_id, default_code="cash")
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


class ExpensePolicyLimitNotFoundError(ValueError):
    """No limit matches — the routers map it to 404."""


def _save_limit(db: Session, limit: ExpensePolicyLimit) -> ExpensePolicyLimit:
    db.add(limit)
    db.flush()
    return limit


def _refuse_if_linked_elsewhere(
    row: ExpensePolicyLimit | None, *, text: str, named: AccountingCategory | None
) -> None:
    """A limit found by its text but linked to a different category than
    the one that name now points at (the category was renamed, and another
    took its old name) must not be changed through that name."""
    if (
        row is not None
        and row.accounting_category_id is not None
        and named is not None
        and row.accounting_category_id != named.id
    ):
        raise ValueError(
            f"the {text!r} limit belongs to a different expense category than the one now "
            f"named {text!r}; change it from its own category instead"
        )


def set_expense_policy_limit(
    db: Session, *, org_id: uuid.UUID, category: str, max_amount_minor: int
) -> ExpensePolicyLimit:
    """Set a limit by category text (the original API). Text naming one of
    the organisation's expenditure categories sets that category's limit;
    other text is refused, except in an organisation with no expenditure
    categories, where limits stay keyed on text as before."""
    if max_amount_minor <= 0:
        raise ValueError("max_amount_minor must be positive")
    text = category.strip()
    if not text:
        raise ValueError("choose an expense category")

    named = _category_named(db, org_id=org_id, name=text)
    same_text = _limit_with_text(db, org_id=org_id, text=text)
    _refuse_if_linked_elsewhere(same_text, text=text, named=named)
    if named is not None:
        return set_category_policy_limit(
            db, org_id=org_id, category_id=named.id, max_amount_minor=max_amount_minor
        )
    if _has_expense_categories(db, org_id=org_id):
        raise _no_category_named(text)

    if same_text is not None:
        same_text.max_amount_minor = max_amount_minor
        return _save_limit(db, same_text)
    return _save_limit(
        db, ExpensePolicyLimit(org_id=org_id, category=text, max_amount_minor=max_amount_minor)
    )


def set_category_policy_limit(
    db: Session, *, org_id: uuid.UUID, category_id: uuid.UUID, max_amount_minor: int
) -> ExpensePolicyLimit:
    """Set the limit for one expenditure category. An unlinked limit with
    the category's exact name is adopted rather than duplicated."""
    if max_amount_minor <= 0:
        raise ValueError("max_amount_minor must be positive")
    chosen = _expenditure_category(db, org_id=org_id, category_id=category_id)

    limit = _limit_linked_to(db, org_id=org_id, category_id=chosen.id)
    if limit is None:
        limit = _limit_with_text(db, org_id=org_id, text=chosen.name)
        if limit is not None and limit.accounting_category_id is not None:
            raise ValueError(
                f"another expense category's limit is still named {chosen.name!r}; "
                "remove that limit before setting this one"
            )
    if limit is None:
        limit = ExpensePolicyLimit(org_id=org_id, category=chosen.name, max_amount_minor=0)
    limit.accounting_category_id = chosen.id
    limit.max_amount_minor = max_amount_minor
    return _save_limit(db, limit)


def delete_expense_policy_limit(
    db: Session, *, org_id: uuid.UUID, category: str
) -> ExpensePolicyLimit:
    """Remove a limit by category text: the limit of the category that
    text names, else the limit with exactly that text."""
    text = category.strip()
    named = _category_named(db, org_id=org_id, name=text)
    if named is not None:
        linked = _limit_linked_to(db, org_id=org_id, category_id=named.id)
        if linked is not None:
            db.delete(linked)
            return linked
    row = _limit_with_text(db, org_id=org_id, text=text)
    if row is None:
        raise ExpensePolicyLimitNotFoundError(f"no policy limit set for category {text!r}")
    _refuse_if_linked_elsewhere(row, text=text, named=named)
    db.delete(row)
    return row


def delete_category_policy_limit(
    db: Session, *, org_id: uuid.UUID, category_id: uuid.UUID
) -> ExpensePolicyLimit:
    limit = _limit_linked_to(db, org_id=org_id, category_id=category_id)
    if limit is None:
        raise ExpensePolicyLimitNotFoundError("no policy limit set for this category")
    db.delete(limit)
    return limit
