import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.chart_account import AccountType, ChartAccount
from app.models.posting_account_mapping import PostingAccountMapping
from app.schemas.posting_account_mappings import PostingAccountMappingOut

# The type guard prevents a role such as ACCOUNTS_PAYABLE from being mapped
# to an expense account. Roles with multiple valid destinations are explicit.
ROLE_ACCOUNT_TYPES: dict[str, frozenset[AccountType]] = {
    "CASH_DEFAULT": frozenset({AccountType.ASSET}),
    "ACCOUNTS_PAYABLE": frozenset({AccountType.LIABILITY}),
    "ACCOUNTS_RECEIVABLE": frozenset({AccountType.ASSET}),
    "VAT_INPUT": frozenset({AccountType.ASSET}),
    "VAT_OUTPUT": frozenset({AccountType.LIABILITY}),
    "WHT_PAYABLE": frozenset({AccountType.LIABILITY}),
    "WHT_RECEIVABLE": frozenset({AccountType.ASSET}),
    "CUSTOMER_CREDITS": frozenset({AccountType.LIABILITY}),
    "PAYROLL_GROSS_EXPENSE": frozenset({AccountType.EXPENSE}),
    "EMPLOYER_PENSION_EXPENSE": frozenset({AccountType.EXPENSE}),
    "NSITF_EXPENSE": frozenset({AccountType.EXPENSE}),
    "ITF_EXPENSE": frozenset({AccountType.EXPENSE}),
    "PAYE_PAYABLE": frozenset({AccountType.LIABILITY}),
    "PENSION_PAYABLE": frozenset({AccountType.LIABILITY}),
    "NHF_PAYABLE": frozenset({AccountType.LIABILITY}),
    "NSITF_PAYABLE": frozenset({AccountType.LIABILITY}),
    "ITF_PAYABLE": frozenset({AccountType.LIABILITY}),
    "NET_PAY_PAYABLE": frozenset({AccountType.LIABILITY}),
    "UNION_DUES_PAYABLE": frozenset({AccountType.LIABILITY}),
    "BENEFIT_RECOVERY": frozenset({AccountType.EXPENSE}),
    "EMPLOYEE_LOAN_RECEIVABLE": frozenset({AccountType.ASSET}),
    "EMPLOYEE_EXPENSE": frozenset({AccountType.EXPENSE}),
    "EMPLOYEE_REIMBURSEMENTS_PAYABLE": frozenset({AccountType.LIABILITY}),
    "CONTRACTOR_EXPENSE": frozenset({AccountType.EXPENSE}),
    "FIXED_ASSETS": frozenset({AccountType.ASSET}),
    "ACCUMULATED_DEPRECIATION": frozenset({AccountType.ASSET}),
    "DEPRECIATION_EXPENSE": frozenset({AccountType.EXPENSE}),
    "DISPOSAL_GAIN_LOSS": frozenset({AccountType.REVENUE, AccountType.EXPENSE}),
    "REVALUATION_SURPLUS": frozenset({AccountType.EQUITY}),
    "REVALUATION_LOSS": frozenset({AccountType.EXPENSE}),
    "RETAINED_EARNINGS": frozenset({AccountType.EQUITY}),
    "OPENING_BALANCE_EQUITY": frozenset({AccountType.EQUITY}),
    "BANK_CHARGES": frozenset({AccountType.EXPENSE}),
}

DEFAULT_ROLE_CODES = {
    "CASH_DEFAULT": "cash",
    "ACCOUNTS_PAYABLE": "accounts_payable",
    "ACCOUNTS_RECEIVABLE": "accounts_receivable",
    "VAT_INPUT": "vat_receivable",
    "VAT_OUTPUT": "vat_payable",
    "WHT_PAYABLE": "wht_payable",
    "PAYROLL_GROSS_EXPENSE": "payroll_expense_gross",
    "EMPLOYER_PENSION_EXPENSE": "payroll_expense_employer_pension",
    "NSITF_EXPENSE": "payroll_expense_nsitf",
    "ITF_EXPENSE": "payroll_expense_itf",
    "PAYE_PAYABLE": "paye_payable",
    "PENSION_PAYABLE": "pension_payable",
    "NHF_PAYABLE": "nhf_payable",
    "NSITF_PAYABLE": "nsitf_payable",
    "ITF_PAYABLE": "itf_payable",
    "NET_PAY_PAYABLE": "net_pay_payable",
    "UNION_DUES_PAYABLE": "union_dues_payable",
    "BENEFIT_RECOVERY": "benefit_deductions_recovered",
    "EMPLOYEE_LOAN_RECEIVABLE": "employee_loan_receivable",
    "EMPLOYEE_EXPENSE": "employee_expense",
    "EMPLOYEE_REIMBURSEMENTS_PAYABLE": "employee_reimbursements_payable",
    "CONTRACTOR_EXPENSE": "contractor_expense",
    "FIXED_ASSETS": "fixed_assets",
    "ACCUMULATED_DEPRECIATION": "accumulated_depreciation",
    "DEPRECIATION_EXPENSE": "depreciation_expense",
    "DISPOSAL_GAIN_LOSS": "disposal_gain_loss",
    "REVALUATION_SURPLUS": "revaluation_surplus",
    "REVALUATION_LOSS": "revaluation_loss",
}


def list_mappings(db: Session, *, org_id: uuid.UUID) -> list[PostingAccountMappingOut]:
    rows = db.execute(
        select(PostingAccountMapping, ChartAccount)
        .join(ChartAccount, ChartAccount.id == PostingAccountMapping.chart_account_id)
        .where(PostingAccountMapping.org_id == org_id)
        .order_by(PostingAccountMapping.role)
    )
    return [
        PostingAccountMappingOut(
            role=mapping.role,
            chart_account_id=account.id,
            account_code=account.code,
            account_number=account.account_number,
            account_name=account.name,
            account_type=account.type.value,
            updated_at=mapping.updated_at,
        )
        for mapping, account in rows
    ]


def update_mapping(
    db: Session,
    *,
    org_id: uuid.UUID,
    role: str,
    chart_account_id: uuid.UUID,
    actor_account_id: uuid.UUID,
) -> PostingAccountMapping:
    if role not in ROLE_ACCOUNT_TYPES:
        raise ValueError(f"unknown posting role: {role}")
    account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == chart_account_id,
            ChartAccount.org_id == org_id,
        )
    )
    if account is None:
        raise ValueError("chart account not found in this organisation")
    if not account.is_active or not account.is_posting:
        raise ValueError("posting roles must map to an active posting account")
    if account.type not in ROLE_ACCOUNT_TYPES[role]:
        allowed = ", ".join(sorted(item.value for item in ROLE_ACCOUNT_TYPES[role]))
        raise ValueError(f"{role} requires an account type of: {allowed}")
    mapping = db.get(PostingAccountMapping, (org_id, role))
    if mapping is None:
        mapping = PostingAccountMapping(
            org_id=org_id, role=role, chart_account_id=chart_account_id, updated_by=actor_account_id
        )
        db.add(mapping)
    else:
        mapping.chart_account_id = chart_account_id
        mapping.updated_by = actor_account_id
    db.flush()
    return mapping


def resolve_posting_account_code(
    db: Session, *, org_id: uuid.UUID, role: str, fallback_code: str
) -> str:
    """Resolve a configured role; preserve the historical slug as safe fallback."""
    mapping = db.get(PostingAccountMapping, (org_id, role))
    if mapping is None:
        return fallback_code
    account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == mapping.chart_account_id,
            ChartAccount.org_id == org_id,
        )
    )
    if account is None:
        raise ValueError(f"posting role {role} points to an unavailable account")
    if not account.is_active:
        raise ValueError(f"posting role {role} points to an inactive account")
    if not account.is_posting:
        raise ValueError(f"posting role {role} points to a header account")
    if account.type not in ROLE_ACCOUNT_TYPES[role]:
        raise ValueError(f"posting role {role} has an invalid account type")
    return account.code


_DEFAULT_ROLE_BY_CODE = {code: role for role, code in DEFAULT_ROLE_CODES.items()}


def resolve_default_posting_code(db: Session, *, org_id: uuid.UUID, default_code: str) -> str:
    role = _DEFAULT_ROLE_BY_CODE.get(default_code)
    if role is None:
        return default_code
    return resolve_posting_account_code(db, org_id=org_id, role=role, fallback_code=default_code)


def ensure_default_mappings(db: Session, *, org_id: uuid.UUID) -> None:
    """Create missing mappings after a chart template is seeded; never overwrite custom choices."""
    for role, code in DEFAULT_ROLE_CODES.items():
        account = db.scalar(
            select(ChartAccount).where(
                ChartAccount.org_id == org_id,
                ChartAccount.code == code,
                ChartAccount.is_active.is_(True),
                ChartAccount.is_posting.is_(True),
            )
        )
        if account is None:
            continue
        mapping = db.get(PostingAccountMapping, (org_id, role))
        if mapping is None:
            db.add(
                PostingAccountMapping(
                    org_id=org_id,
                    role=role,
                    chart_account_id=account.id,
                )
            )
    db.flush()
