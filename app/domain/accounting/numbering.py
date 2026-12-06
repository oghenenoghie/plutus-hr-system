"""Account numbers and categories for the chart of accounts.

An account's `code` (the slug every ledger line is posted to, e.g. `cash`)
never changes: history is written against it. Accountants work with the
account *number* instead ("1000 Cash and Bank"), which sits in a range by
category, and the category says where the account is reported: which
section of the balance sheet, or of the profit and loss account
(ACCOUNTING_IMPLEMENTATION_AUDIT.md §15.3, §16).

Default ranges, four digits as §16.3 proposes, with the profit and loss side
split into revenue, cost of sales and overheads as the reviewing accountant
asked. An organisation can move them (accounting_settings.
account_number_ranges, audit A3) as long as they stay four digits and don't
overlap:

    1000-1499  current assets          2000-2499  current liabilities
    1500-1999  non-current assets      2500-2999  non-current liabilities
    3000-3999  equity (capital and reserves)
    4000-4799  revenue                 4800-4999  other income
    5000-5999  cost of sales           6000-7999  overheads (operating expenses)
"""

import enum
from collections.abc import Iterable, Mapping, Sequence
from itertools import pairwise

# The chart account types (app.models.chart_account.AccountType values),
# kept as plain strings so this module stays free of the ORM; AccountType
# is a str enum, so its members compare equal to these.
ASSET = "asset"
LIABILITY = "liability"
EQUITY = "equity"
REVENUE = "revenue"
EXPENSE = "expense"


class AccountCategory(str, enum.Enum):
    CURRENT_ASSET = "current_asset"
    NON_CURRENT_ASSET = "non_current_asset"
    CURRENT_LIABILITY = "current_liability"
    NON_CURRENT_LIABILITY = "non_current_liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    OTHER_INCOME = "other_income"
    COST_OF_SALES = "cost_of_sales"
    OPERATING_EXPENSE = "operating_expense"


CATEGORY_TYPE: dict[AccountCategory, str] = {
    AccountCategory.CURRENT_ASSET: ASSET,
    AccountCategory.NON_CURRENT_ASSET: ASSET,
    AccountCategory.CURRENT_LIABILITY: LIABILITY,
    AccountCategory.NON_CURRENT_LIABILITY: LIABILITY,
    AccountCategory.EQUITY: EQUITY,
    AccountCategory.REVENUE: REVENUE,
    AccountCategory.OTHER_INCOME: REVENUE,
    AccountCategory.COST_OF_SALES: EXPENSE,
    AccountCategory.OPERATING_EXPENSE: EXPENSE,
}

CATEGORY_RANGES: dict[AccountCategory, tuple[int, int]] = {
    AccountCategory.CURRENT_ASSET: (1000, 1499),
    AccountCategory.NON_CURRENT_ASSET: (1500, 1999),
    AccountCategory.CURRENT_LIABILITY: (2000, 2499),
    AccountCategory.NON_CURRENT_LIABILITY: (2500, 2999),
    AccountCategory.EQUITY: (3000, 3999),
    AccountCategory.REVENUE: (4000, 4799),
    AccountCategory.OTHER_INCOME: (4800, 4999),
    AccountCategory.COST_OF_SALES: (5000, 5999),
    AccountCategory.OPERATING_EXPENSE: (6000, 7999),
}

CATEGORY_LABELS: dict[AccountCategory, str] = {
    AccountCategory.CURRENT_ASSET: "Current assets",
    AccountCategory.NON_CURRENT_ASSET: "Non-current assets",
    AccountCategory.CURRENT_LIABILITY: "Current liabilities",
    AccountCategory.NON_CURRENT_LIABILITY: "Non-current liabilities",
    AccountCategory.EQUITY: "Capital and reserves",
    AccountCategory.REVENUE: "Revenue",
    AccountCategory.OTHER_INCOME: "Other income",
    AccountCategory.COST_OF_SALES: "Cost of sales",
    AccountCategory.OPERATING_EXPENSE: "Overheads",
}

# Where an account of each type goes when nothing more specific is known
# (a custom account, or a country payroll account like ssnit_payable).
DEFAULT_CATEGORY: dict[str, AccountCategory] = {
    ASSET: AccountCategory.CURRENT_ASSET,
    LIABILITY: AccountCategory.CURRENT_LIABILITY,
    EQUITY: AccountCategory.EQUITY,
    REVENUE: AccountCategory.REVENUE,
    EXPENSE: AccountCategory.OPERATING_EXPENSE,
}

_CA = AccountCategory.CURRENT_ASSET
_NCA = AccountCategory.NON_CURRENT_ASSET
_CL = AccountCategory.CURRENT_LIABILITY
_NCL = AccountCategory.NON_CURRENT_LIABILITY
_EQ = AccountCategory.EQUITY
_REV = AccountCategory.REVENUE
_OI = AccountCategory.OTHER_INCOME
_COS = AccountCategory.COST_OF_SALES
_OPEX = AccountCategory.OPERATING_EXPENSE

# The accounts the system posts to, at the numbers the audit's default chart
# (§15.3) gives them, with payroll and the other overheads moved to the
# 6000s so that 5000s are cost of sales.
SYSTEM_ACCOUNT_NUMBERS: dict[str, tuple[str, AccountCategory]] = {
    "cash": ("1000", _CA),
    "accounts_receivable": ("1200", _CA),
    "employee_loan_receivable": ("1210", _CA),
    "vat_receivable": ("1300", _CA),
    "wht_receivable": ("1310", _CA),
    "inventory": ("1400", _CA),
    "fixed_assets": ("1500", _NCA),
    "accumulated_depreciation": ("1590", _NCA),
    "right_of_use_assets": ("1600", _NCA),
    "accumulated_amortisation": ("1690", _NCA),
    "accounts_payable": ("2000", _CL),
    "grni": ("2010", _CL),
    "net_pay_payable": ("2110", _CL),
    "paye_payable": ("2120", _CL),
    "pension_payable": ("2130", _CL),
    "nhf_payable": ("2140", _CL),
    "nsitf_payable": ("2150", _CL),
    "itf_payable": ("2160", _CL),
    "union_dues_payable": ("2170", _CL),
    "employee_reimbursements_payable": ("2180", _CL),
    "vat_payable": ("2210", _CL),
    "wht_payable": ("2220", _CL),
    "customer_credits": ("2300", _CL),
    "loans_due_within_one_year": ("2400", _CL),
    "lease_liability": ("2500", _NCL),
    "loans_due_after_one_year": ("2600", _NCL),
    "share_capital": ("3000", _EQ),
    "retained_earnings": ("3100", _EQ),
    "revaluation_surplus": ("3300", _EQ),
    "opening_balance_equity": ("3900", _EQ),
    "inventory_opening_balance": ("3910", _EQ),
    "revenue": ("4000", _REV),
    "service_revenue": ("4100", _REV),
    "other_income": ("4800", _OI),
    "inventory_consumption": ("5000", _COS),
    "payroll_expense_gross": ("6010", _OPEX),
    "payroll_expense_employer_pension": ("6020", _OPEX),
    "payroll_expense_nsitf": ("6030", _OPEX),
    "payroll_expense_itf": ("6040", _OPEX),
    "benefit_deductions_recovered": ("6050", _OPEX),
    "contractor_expense": ("6100", _OPEX),
    "depreciation_expense": ("6800", _OPEX),
    "amortisation_expense": ("6810", _OPEX),
    "revaluation_loss": ("6820", _OPEX),
    "disposal_gain_loss": ("6830", _OPEX),
    "inventory_adjustment": ("6900", _OPEX),
}


def _plain(account_type: str) -> str:
    # An AccountType member formats as "AccountType.ASSET"; its value is "asset".
    return str(getattr(account_type, "value", account_type))


def category_for(code: str, account_type: str) -> AccountCategory:
    """The system category for a code the system posts to, else the default
    for the account's type."""
    known = SYSTEM_ACCOUNT_NUMBERS.get(code)
    if known is not None and CATEGORY_TYPE[known[1]] == account_type:
        return known[1]
    return DEFAULT_CATEGORY[account_type]


def check_category(category: AccountCategory, account_type: str) -> None:
    if CATEGORY_TYPE[category] != account_type:
        raise ValueError(
            f"{CATEGORY_LABELS[category]} accounts are {CATEGORY_TYPE[category]} accounts, "
            f"not {_plain(account_type)}"
        )


Ranges = Mapping[AccountCategory, tuple[int, int]]

# Account numbers are four digits (audit A3).
NUMBER_MIN = 1000
NUMBER_MAX = 9999


def ranges_with_overrides(
    overrides: Mapping[str, Sequence[int]] | None,
) -> dict[AccountCategory, tuple[int, int]]:
    """Every category's range: the organisation's own where it has moved
    one (accounting_settings.account_number_ranges), else the default. A
    stored key that is no longer a category is ignored."""
    ranges = dict(CATEGORY_RANGES)
    known = {category.value for category in AccountCategory}
    for key, bounds in (overrides or {}).items():
        if key in known:
            ranges[AccountCategory(key)] = (int(bounds[0]), int(bounds[1]))
    return ranges


def check_ranges(ranges: Ranges) -> None:
    """A complete set of ranges: one per category, each four digits with its
    start no later than its end, and no number in two categories' ranges."""
    missing = [category for category in AccountCategory if category not in ranges]
    if missing:
        raise ValueError(
            "every category needs a range; missing: "
            + ", ".join(CATEGORY_LABELS[category] for category in missing)
        )
    for category, (low, high) in ranges.items():
        label = CATEGORY_LABELS[category]
        if not NUMBER_MIN <= low <= NUMBER_MAX or not NUMBER_MIN <= high <= NUMBER_MAX:
            raise ValueError(f"{label}: account numbers are four digits, {NUMBER_MIN}–{NUMBER_MAX}")
        if low > high:
            raise ValueError(f"{label}: the range starts at {low}, after it ends at {high}")
    ordered = sorted(ranges.items(), key=lambda item: item[1][0])
    for (before, (_, before_high)), (after, (after_low, _)) in pairwise(ordered):
        if after_low <= before_high:
            raise ValueError(
                f"{CATEGORY_LABELS[before]} and {CATEGORY_LABELS[after]} ranges overlap"
            )


def in_range(number: str, category: AccountCategory, ranges: Ranges | None = None) -> bool:
    low, high = (ranges or CATEGORY_RANGES)[category]
    return number.isdigit() and len(number) == 4 and low <= int(number) <= high


def check_number(number: str, category: AccountCategory, ranges: Ranges | None = None) -> None:
    """A number is four digits within its category's range: the
    organisation's range when `ranges` is given, else the default."""
    if not in_range(number, category, ranges):
        low, high = (ranges or CATEGORY_RANGES)[category]
        raise ValueError(
            f"{CATEGORY_LABELS[category]} accounts are numbered {low}–{high}; "
            f"{number!r} isn't in that range"
        )


def next_free_number(
    category: AccountCategory,
    taken: Iterable[str],
    ranges: Ranges | None = None,
    *,
    after: str | None = None,
) -> str:
    """The lowest unused number in the category's range, in steps of 10 when
    there's room (1010, 1020, ...) so related accounts can go in between,
    and otherwise the lowest unused number at all.

    With `after` (a parent account's number inside the range), the search
    starts just above it, so a child lands next to its parent (audit §16.3);
    if everything above the parent is taken, the whole range is searched."""
    low, high = (ranges or CATEGORY_RANGES)[category]
    used = {int(number) for number in taken if number.isdigit()}
    starts = [low]
    if after is not None and after.isdigit() and low <= int(after) < high:
        starts.insert(0, int(after) + 1)
    for start in starts:
        first_ten = -(-start // 10) * 10  # the first multiple of 10 at or above start
        for candidate in range(first_ten, high + 1, 10):
            if candidate not in used:
                return str(candidate)
        for candidate in range(start, high + 1):
            if candidate not in used:
                return str(candidate)
    raise ValueError(f"every number from {low} to {high} is in use")


def number_for(
    code: str, account_type: str, taken: Iterable[str], ranges: Ranges | None = None
) -> tuple[str, AccountCategory]:
    """The number and category a new account gets: the system number if it
    has one, that number is free and it is inside the organisation's range
    for the category, else the next free one in that range."""
    taken_set = set(taken)
    category = category_for(code, account_type)
    known = SYSTEM_ACCOUNT_NUMBERS.get(code)
    if (
        known is not None
        and known[1] == category
        and known[0] not in taken_set
        and in_range(known[0], category, ranges)
    ):
        return known[0], category
    return next_free_number(category, taken_set, ranges), category
