"""The default chart of accounts proposed in ACCOUNTING_IMPLEMENTATION_AUDIT.md
§15.3, for preview only.

The audit is explicit that this is a template: a qualified accountant must
review it before it is offered to customers (assumption A27, Appendix D).
Until that review is done it is shown to admins as a reference and is never
applied to an organisation's chart, and nothing here changes an account an
organisation already has.

Numbers follow the live ranges in numbering.py rather than the ones printed
in §15.3: the reviewing accountant asked for cost of sales in the 5000s, so
payroll and the other overheads moved to the 6000s, and other income to the
4800s. Every account the system posts to keeps the number in
SYSTEM_ACCOUNT_NUMBERS, so the preview and a seeded chart agree.
"""

import enum
from dataclasses import dataclass

from app.domain.accounting.numbering import (
    ASSET,
    EQUITY,
    EXPENSE,
    LIABILITY,
    REVENUE,
    SYSTEM_ACCOUNT_NUMBERS,
    AccountCategory,
)

REVIEW_STATUS = "pending_accountant_review"
REVIEW_NOTE = (
    "This template hasn't been reviewed by a qualified accountant yet (audit A27). "
    "It is shown for reference only and is never applied to your chart automatically."
)


class TemplateAccountKind(str, enum.Enum):
    # The system posts to it; it is added to an organisation's chart when
    # the feature that posts to it needs it.
    SYSTEM = "system"
    # A non-posting group in the chart tree (audit A4).
    HEADER = "header"
    # A suggested account the organisation would choose to add.
    OPTIONAL = "optional"


@dataclass(frozen=True)
class TemplateAccount:
    account_number: str
    name: str
    type: str
    category: AccountCategory
    code: str
    kind: TemplateAccountKind
    note: str | None = None

    @property
    def is_posting(self) -> bool:
        return self.kind != TemplateAccountKind.HEADER


def _system(code: str, name: str, account_type: str, note: str | None = None) -> TemplateAccount:
    number, category = SYSTEM_ACCOUNT_NUMBERS[code]
    return TemplateAccount(
        number, name, account_type, category, code, TemplateAccountKind.SYSTEM, note
    )


def _header(
    number: str,
    name: str,
    account_type: str,
    category: AccountCategory,
    code: str,
    note: str | None = None,
) -> TemplateAccount:
    return TemplateAccount(
        number, name, account_type, category, code, TemplateAccountKind.HEADER, note
    )


def _optional(
    number: str,
    name: str,
    account_type: str,
    category: AccountCategory,
    code: str,
    note: str | None = None,
) -> TemplateAccount:
    return TemplateAccount(
        number, name, account_type, category, code, TemplateAccountKind.OPTIONAL, note
    )


_CA = AccountCategory.CURRENT_ASSET
_CL = AccountCategory.CURRENT_LIABILITY
_EQ = AccountCategory.EQUITY
_OPEX = AccountCategory.OPERATING_EXPENSE

CHART_TEMPLATE: tuple[TemplateAccount, ...] = (
    _system("cash", "Cash on Hand", ASSET),
    _header(
        "1100",
        "Bank Accounts",
        ASSET,
        _CA,
        "hdr_bank_accounts",
        "Each company bank account would sit under it.",
    ),
    _system("accounts_receivable", "Accounts Receivable", ASSET),
    _system("employee_loan_receivable", "Employee Loans Receivable", ASSET),
    _system("vat_receivable", "VAT Receivable (Input VAT)", ASSET),
    _system("wht_receivable", "WHT Receivable (tax credits)", ASSET),
    _system("inventory", "Inventory", ASSET),
    _system("fixed_assets", "Fixed Assets", ASSET),
    _system("accumulated_depreciation", "Accumulated Depreciation", ASSET, "Contra-asset."),
    _system("accounts_payable", "Accounts Payable", LIABILITY),
    _header("2100", "Payroll Liabilities", LIABILITY, _CL, "hdr_payroll_liabilities"),
    _system("net_pay_payable", "Net Pay Payable", LIABILITY),
    _system("paye_payable", "PAYE Payable", LIABILITY),
    _system("pension_payable", "Pension Payable", LIABILITY),
    _system("nhf_payable", "NHF Payable", LIABILITY),
    _system("nsitf_payable", "NSITF Payable", LIABILITY),
    _system("itf_payable", "ITF Payable", LIABILITY),
    _system("union_dues_payable", "Union Dues Payable", LIABILITY),
    _system("employee_reimbursements_payable", "Employee Reimbursements Payable", LIABILITY),
    _header("2200", "Tax Liabilities", LIABILITY, _CL, "hdr_tax_liabilities"),
    _system("vat_payable", "VAT Payable (Output VAT)", LIABILITY),
    _system("wht_payable", "WHT Payable", LIABILITY),
    _system("customer_credits", "Customer Credits / Unapplied Receipts", LIABILITY),
    _system("share_capital", "Share Capital / Owner's Equity", EQUITY),
    _system("retained_earnings", "Retained Earnings", EQUITY),
    _optional(
        "3200",
        "Current Year Earnings",
        EQUITY,
        _EQ,
        "current_year_earnings",
        "Posted to only by a year-end close.",
    ),
    _system("revaluation_surplus", "Revaluation Surplus", EQUITY),
    _system("opening_balance_equity", "Opening Balance Equity", EQUITY),
    _system("revenue", "Revenue", REVENUE),
    _system("service_revenue", "Service Revenue", REVENUE),
    _system("other_income", "Other Income", REVENUE),
    _header("6000", "Payroll Costs", EXPENSE, _OPEX, "hdr_payroll_costs"),
    _system("payroll_expense_gross", "Salaries and Wages (Gross Pay)", EXPENSE),
    _system("payroll_expense_employer_pension", "Employer Pension Contribution", EXPENSE),
    _system("payroll_expense_nsitf", "NSITF Contribution", EXPENSE),
    _system("payroll_expense_itf", "ITF Levy", EXPENSE),
    _system(
        "benefit_deductions_recovered",
        "Staff Benefits Recovered",
        EXPENSE,
        "Contra-expense; its type still needs an accountant's decision (audit A18).",
    ),
    _system("contractor_expense", "Contractor Expense", EXPENSE),
    _optional("6200", "Rent", EXPENSE, _OPEX, "rent_expense"),
    _optional("6300", "Utilities", EXPENSE, _OPEX, "utilities_expense"),
    _optional("6400", "Office Expenses", EXPENSE, _OPEX, "office_expense"),
    _optional("6500", "Transportation", EXPENSE, _OPEX, "transport_expense"),
    _optional("6600", "Bank Charges", EXPENSE, _OPEX, "bank_charges"),
    _optional("6700", "Professional Services", EXPENSE, _OPEX, "professional_fees"),
    _optional("6750", "Repairs and Maintenance", EXPENSE, _OPEX, "repairs_maintenance"),
    _system("depreciation_expense", "Depreciation", EXPENSE),
    _system("revaluation_loss", "Revaluation Loss", EXPENSE),
    _system("disposal_gain_loss", "Gain/Loss on Disposal", EXPENSE),
    _optional("7900", "Other Operating Expenses", EXPENSE, _OPEX, "other_operating_expense"),
)
