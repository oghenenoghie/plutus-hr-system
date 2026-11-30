import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compliance.engine.rules import CountryRuleSet
from app.domain.accounting.numbering import (
    AccountCategory,
    category_for,
    check_category,
    check_number,
    next_free_number,
    number_for,
)
from app.domain.inventory.accounting import (
    ADJUSTMENT_ACCOUNT,
    CONSUMPTION_ACCOUNT,
    GRNI_ACCOUNT,
    INVENTORY_ACCOUNT,
    OPENING_BALANCE_ACCOUNT,
)
from app.models.chart_account import AccountType, ChartAccount
from app.services.jurisdiction import organisation_country
from app.services.posting_account_mappings import ensure_default_mappings

# The account codes payroll and WHT already write into ledger_entries.account
# (app/domain/payroll/postings.py, app/services/wht.py) — seeded so General
# Ledger has something to categorize those postings by from day one.
DEFAULT_ACCOUNTS: tuple[tuple[str, str, AccountType], ...] = (
    ("cash", "Cash and Bank", AccountType.ASSET),
    ("employee_loan_receivable", "Employee Loans Receivable", AccountType.ASSET),
    ("payroll_expense_gross", "Payroll Expense — Gross Pay", AccountType.EXPENSE),
    (
        "payroll_expense_employer_pension",
        "Payroll Expense — Employer Pension",
        AccountType.EXPENSE,
    ),
    ("payroll_expense_nsitf", "Payroll Expense — NSITF", AccountType.EXPENSE),
    ("contractor_expense", "Contractor Expense", AccountType.EXPENSE),
    ("benefit_deductions_recovered", "Benefit Deductions Recovered", AccountType.EXPENSE),
    ("union_dues_payable", "Union Dues Payable", AccountType.LIABILITY),
    ("itf_payable", "ITF Payable", AccountType.LIABILITY),
    ("payroll_expense_itf", "Payroll Expense — ITF", AccountType.EXPENSE),
    ("paye_payable", "PAYE Payable", AccountType.LIABILITY),
    ("pension_payable", "Pension Payable", AccountType.LIABILITY),
    ("nhf_payable", "NHF Payable", AccountType.LIABILITY),
    ("nsitf_payable", "NSITF Payable", AccountType.LIABILITY),
    ("wht_payable", "WHT Payable", AccountType.LIABILITY),
    ("vat_receivable", "VAT Receivable", AccountType.ASSET),
    # Output VAT charged on customer invoices, owed on to the tax authority.
    ("vat_payable", "VAT Payable", AccountType.LIABILITY),
    ("net_pay_payable", "Net Pay Payable", AccountType.LIABILITY),
    ("employee_expense", "Employee Business Expenses", AccountType.EXPENSE),
    ("employee_reimbursements_payable", "Employee Reimbursements Payable", AccountType.LIABILITY),
    ("accounts_payable", "Accounts Payable", AccountType.LIABILITY),
    ("accounts_receivable", "Accounts Receivable", AccountType.ASSET),
    ("revenue", "Revenue", AccountType.REVENUE),
    ("fixed_assets", "Fixed Assets", AccountType.ASSET),
    (
        "accumulated_depreciation",
        "Accumulated Depreciation",
        AccountType.ASSET,
    ),
    ("depreciation_expense", "Depreciation Expense", AccountType.EXPENSE),
    ("disposal_gain_loss", "Gain/Loss on Disposal", AccountType.EXPENSE),
    ("revaluation_surplus", "Revaluation Surplus", AccountType.EQUITY),
    ("revaluation_loss", "Revaluation Loss", AccountType.EXPENSE),
    # What the shareholders put in; a manual journal records it.
    ("share_capital", "Share Capital", AccountType.EQUITY),
    # Money the business has borrowed, in two parts as the balance sheet
    # reports it: what's repayable in the coming year (a current liability)
    # and the rest (long-term). Manual journals record the loan, its
    # repayments, and each year's move of the next year's instalments from
    # the second account to the first.
    ("loans_due_within_one_year", "Loans — due within one year", AccountType.LIABILITY),
    ("loans_due_after_one_year", "Loans — due after more than one year", AccountType.LIABILITY),
)


# Statutory accounts only Nigerian payroll posts to; an organisation in
# another country doesn't get them, so its chart doesn't name schemes it
# doesn't have.
_NIGERIA_ONLY_ACCOUNTS = frozenset(
    {
        "payroll_expense_nsitf",
        "nhf_payable",
        "nsitf_payable",
        "itf_payable",
        "payroll_expense_itf",
    }
)


# The accounts inventory posts to (docs/architecture/inventory-integration.md
# §15), seeded when an organisation's inventory accounting starts.
INVENTORY_ACCOUNTS: tuple[tuple[str, str, AccountType], ...] = (
    (INVENTORY_ACCOUNT, "Inventory", AccountType.ASSET),
    (GRNI_ACCOUNT, "Goods Received Not Invoiced", AccountType.LIABILITY),
    (CONSUMPTION_ACCOUNT, "Inventory Consumption", AccountType.EXPENSE),
    (ADJUSTMENT_ACCOUNT, "Inventory Adjustments and Write-offs", AccountType.EXPENSE),
    (OPENING_BALANCE_ACCOUNT, "Inventory Opening Balance", AccountType.EQUITY),
)


# What a brought-forward balance posts against: an asset the organisation
# already owned when it started using Plutus (register_fixed_asset with
# opening_balance). The account ACCOUNTING_IMPLEMENTATION_AUDIT.md §15.3
# plans (3900, opening_balance_equity) and §20.3 posts opening balances
# against, seeded the first time it's needed, the way inventory seeds its
# own accounts.
OPENING_BALANCE_EQUITY_ACCOUNT = "opening_balance_equity"


# What a leased asset posts to (IFRS 16 / Section 20 shape): the right to
# use the asset against the lease liability, amortised over the lease.
LEASE_ACCOUNTS: tuple[tuple[str, str, AccountType], ...] = (
    ("right_of_use_assets", "Right-of-Use Assets", AccountType.ASSET),
    ("accumulated_amortisation", "Accumulated Amortisation", AccountType.ASSET),
    ("lease_liability", "Lease Liability", AccountType.LIABILITY),
    ("amortisation_expense", "Amortisation Expense", AccountType.EXPENSE),
)


def seed_lease_accounts(db: Session, *, org_id: uuid.UUID) -> list[ChartAccount]:
    """Idempotent, seeded the first time an organisation records a lease."""
    return _seed(db, org_id=org_id, accounts=LEASE_ACCOUNTS)


def seed_opening_balance_equity_account(db: Session, *, org_id: uuid.UUID) -> list[ChartAccount]:
    """Idempotent. An account the org already has is left alone, even if
    deactivated: posting to it then fails loudly."""
    return _seed(
        db,
        org_id=org_id,
        accounts=((OPENING_BALANCE_EQUITY_ACCOUNT, "Opening Balance Equity", AccountType.EQUITY),),
    )


def seed_default_chart_of_accounts(db: Session, *, org_id: uuid.UUID) -> list[ChartAccount]:
    """Idempotent: only inserts codes the org doesn't already have, so it's
    safe to call against an org that has already customized its chart."""
    accounts = DEFAULT_ACCOUNTS
    if organisation_country(db, org_id) != "NG":
        accounts = tuple(a for a in DEFAULT_ACCOUNTS if a[0] not in _NIGERIA_ONLY_ACCOUNTS)
    seeded = _seed(db, org_id=org_id, accounts=accounts)
    ensure_default_mappings(db, org_id=org_id)
    return seeded


# Accounts an engine payslip credits for what comes off the statutory net pay
# (Nigeria's payslip postings use the same three).
PAYROLL_DEDUCTION_ACCOUNTS: tuple[tuple[str, str, AccountType], ...] = (
    ("employee_loan_receivable", "Employee Loans Receivable", AccountType.ASSET),
    ("benefit_deductions_recovered", "Benefit Deductions Recovered", AccountType.EXPENSE),
    ("union_dues_payable", "Union Dues Payable", AccountType.LIABILITY),
)


def seed_rule_set_accounts(
    db: Session, *, org_id: uuid.UUID, rule_set: CountryRuleSet
) -> list[ChartAccount]:
    """Idempotent: the default chart, the payroll deduction accounts, and
    every payable and expense account the country's rule set names, so an
    engine pay run's postings can be checked against the chart. An account
    the org already has is left as it is."""
    created = seed_default_chart_of_accounts(db, org_id=org_id)
    accounts: dict[str, tuple[str, str, AccountType]] = {
        code: (code, name, kind) for code, name, kind in PAYROLL_DEDUCTION_ACCOUNTS
    }

    def add(code: str, name: str, kind: AccountType) -> None:
        accounts.setdefault(code, (code, name, kind))

    tax = rule_set.income_tax
    add(tax.liability_account, f"{tax.name} Payable", AccountType.LIABILITY)
    for rule in rule_set.contributions:
        add(rule.liability_account, f"{rule.name} Payable", AccountType.LIABILITY)
        if rule.expense_account:
            add(rule.expense_account, f"Payroll Expense — {rule.name}", AccountType.EXPENSE)
    for levy in rule_set.payroll_levies:
        add(levy.liability_account, f"{levy.name} Payable", AccountType.LIABILITY)
        add(levy.expense_account, f"Payroll Expense — {levy.name}", AccountType.EXPENSE)
    return created + _seed(db, org_id=org_id, accounts=tuple(accounts.values()))


VAT_ACCOUNTS: tuple[tuple[str, str, AccountType], ...] = (
    ("vat_payable", "VAT Payable", AccountType.LIABILITY),
)


def seed_vat_accounts(db: Session, *, org_id: uuid.UUID) -> list[ChartAccount]:
    """Idempotent: the output VAT account, for an organisation whose chart was
    seeded before it was among the defaults."""
    return _seed(db, org_id=org_id, accounts=VAT_ACCOUNTS)


def seed_inventory_accounts(db: Session, *, org_id: uuid.UUID) -> list[ChartAccount]:
    """Idempotent, like the default chart. An account the org already has is
    left alone, even if deactivated: posting to it then fails loudly rather
    than the seed quietly reviving it."""
    return _seed(db, org_id=org_id, accounts=INVENTORY_ACCOUNTS)


def _taken_numbers(db: Session, org_id: uuid.UUID) -> set[str]:
    return set(db.scalars(select(ChartAccount.account_number).where(ChartAccount.org_id == org_id)))


def _seed(
    db: Session, *, org_id: uuid.UUID, accounts: tuple[tuple[str, str, AccountType], ...]
) -> list[ChartAccount]:
    existing_codes = set(db.scalars(select(ChartAccount.code).where(ChartAccount.org_id == org_id)))
    taken = _taken_numbers(db, org_id)
    created = []
    for code, name, account_type in accounts:
        if code in existing_codes:
            continue
        number, category = number_for(code, account_type, taken)
        taken.add(number)
        account = ChartAccount(
            org_id=org_id,
            code=code,
            account_number=number,
            category=category.value,
            name=name,
            type=account_type,
            is_system=True,
        )
        db.add(account)
        created.append(account)
    if created:
        db.flush()
    return created


class ChartAccountError(ValueError):
    """A new account the chart can't take: a number outside its category's
    range, a category that doesn't match its type, or a code or number
    already in use."""


def next_account_number(db: Session, *, org_id: uuid.UUID, category: AccountCategory) -> str:
    try:
        return next_free_number(category, _taken_numbers(db, org_id))
    except ValueError as exc:
        raise ChartAccountError(str(exc)) from exc


def register_chart_account(
    db: Session,
    *,
    org_id: uuid.UUID,
    name: str,
    type: AccountType,
    code: str | None = None,
    account_number: str | None = None,
    category: AccountCategory | None = None,
    parent_id: uuid.UUID | None = None,
    is_posting: bool = True,
) -> ChartAccount:
    """A user's own account. With no number, the next free one in the
    category's range; with no category, the default for its type; with no
    code, one made from the number (acct_6110), which ledger lines then post
    to."""
    category = category or category_for(code or "", type)
    try:
        check_category(category, type)
        taken = _taken_numbers(db, org_id)
        if account_number is None:
            account_number = next_free_number(category, taken)
        else:
            account_number = account_number.strip()
            check_number(account_number, category)
    except ValueError as exc:
        raise ChartAccountError(str(exc)) from exc
    if account_number in taken:
        raise ChartAccountError(f"account number {account_number} is already in use")
    code = (code or "").strip() or f"acct_{account_number}"
    if db.scalar(
        select(ChartAccount.id).where(ChartAccount.org_id == org_id, ChartAccount.code == code)
    ):
        raise ChartAccountError(f"an account with the code {code!r} already exists")
    level = 1
    if parent_id is not None:
        parent = db.scalar(
            select(ChartAccount).where(
                ChartAccount.id == parent_id,
                ChartAccount.org_id == org_id,
            )
        )
        if parent is None:
            raise ChartAccountError("parent account not found in this organisation")
        if parent.type != type:
            raise ChartAccountError("a child account must have the same type as its parent")
        if parent.is_posting:
            raise ChartAccountError("a posting account cannot have child accounts")
        level = parent.level + 1

    account = ChartAccount(
        org_id=org_id,
        parent_id=parent_id,
        level=level,
        is_posting=is_posting,
        code=code,
        account_number=account_number,
        category=category.value,
        name=name.strip(),
        type=type,
    )
    db.add(account)
    db.flush()
    return account
