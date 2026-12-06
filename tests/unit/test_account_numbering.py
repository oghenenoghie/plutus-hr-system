"""Configurable account-number ranges (audit A3) and the proposed default
chart (§15.3), which is preview data pending an accountant's review."""

import pytest

from app.domain.accounting.chart_template import (
    CHART_TEMPLATE,
    REVIEW_STATUS,
    TemplateAccountKind,
)
from app.domain.accounting.numbering import (
    CATEGORY_RANGES,
    CATEGORY_TYPE,
    SYSTEM_ACCOUNT_NUMBERS,
    AccountCategory,
    check_number,
    check_ranges,
    in_range,
    next_free_number,
    number_for,
    ranges_with_overrides,
)


def test_default_ranges_are_a_valid_set() -> None:
    check_ranges(CATEGORY_RANGES)


def test_overrides_replace_only_the_categories_given() -> None:
    ranges = ranges_with_overrides({"revenue": [4000, 4499], "no_longer_a_category": [1, 2]})
    assert ranges[AccountCategory.REVENUE] == (4000, 4499)
    assert ranges[AccountCategory.OTHER_INCOME] == CATEGORY_RANGES[AccountCategory.OTHER_INCOME]
    assert ranges_with_overrides(None) == CATEGORY_RANGES


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({AccountCategory.REVENUE: (4000, 4900)}, "overlap"),
        ({AccountCategory.REVENUE: (400, 4799)}, "four digits"),
        ({AccountCategory.REVENUE: (4000, 10000)}, "four digits"),
        ({AccountCategory.REVENUE: (4700, 4000)}, "after it ends"),
    ],
)
def test_invalid_range_sets_are_rejected(
    changes: dict[AccountCategory, tuple[int, int]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        check_ranges({**CATEGORY_RANGES, **changes})


def test_a_range_set_missing_a_category_is_rejected() -> None:
    ranges = dict(CATEGORY_RANGES)
    del ranges[AccountCategory.EQUITY]
    with pytest.raises(ValueError, match="Capital and reserves"):
        check_ranges(ranges)


def test_numbers_are_checked_against_the_organisations_range() -> None:
    ranges = ranges_with_overrides({"revenue": [4000, 4499], "other_income": [4500, 4999]})
    check_number("4400", AccountCategory.REVENUE, ranges)
    with pytest.raises(ValueError, match="4000–4499"):
        check_number("4600", AccountCategory.REVENUE, ranges)
    # The default still applies when no ranges are given.
    check_number("4600", AccountCategory.REVENUE)


def test_next_free_number_uses_the_organisations_range() -> None:
    ranges = ranges_with_overrides({"revenue": [4000, 4499], "other_income": [4500, 4999]})
    assert next_free_number(AccountCategory.OTHER_INCOME, set(), ranges) == "4500"
    assert next_free_number(AccountCategory.OTHER_INCOME, {"4500"}, ranges) == "4510"


def test_next_free_number_after_a_parent_lands_next_to_it() -> None:
    category = AccountCategory.CURRENT_LIABILITY
    assert next_free_number(category, {"2000", "2300"}, after="2300") == "2310"
    assert next_free_number(category, {"2000", "2300", "2310"}, after="2300") == "2320"
    # A parent at an odd number still gives the next round ten.
    assert next_free_number(category, {"2305"}, after="2305") == "2310"
    # A parent outside the range is ignored.
    assert next_free_number(category, {"2000"}, after="1500") == "2010"


def test_next_free_number_falls_back_below_the_parent_when_above_is_full() -> None:
    ranges = {**CATEGORY_RANGES, AccountCategory.EQUITY: (3000, 3002)}
    assert next_free_number(AccountCategory.EQUITY, {"3001", "3002"}, ranges, after="3001") == (
        "3000"
    )


def test_system_accounts_move_into_the_organisations_range() -> None:
    ranges = ranges_with_overrides({"revenue": [4100, 4499], "other_income": [4500, 4999]})
    # "revenue" is 4000 by default, which this organisation's range excludes.
    assert number_for("revenue", "revenue", set(), ranges) == ("4100", AccountCategory.REVENUE)
    assert number_for("revenue", "revenue", set()) == ("4000", AccountCategory.REVENUE)


def test_chart_template_is_pending_review_and_consistent() -> None:
    assert REVIEW_STATUS == "pending_accountant_review"
    numbers = [account.account_number for account in CHART_TEMPLATE]
    codes = [account.code for account in CHART_TEMPLATE]
    assert len(set(numbers)) == len(numbers)
    assert len(set(codes)) == len(codes)
    for account in CHART_TEMPLATE:
        assert CATEGORY_TYPE[account.category] == account.type, account.code
        assert in_range(account.account_number, account.category), account.code
        if account.kind == TemplateAccountKind.SYSTEM:
            # The template agrees with the numbers the system seeds.
            assert SYSTEM_ACCOUNT_NUMBERS[account.code] == (
                account.account_number,
                account.category,
            )
        else:
            assert account.code not in SYSTEM_ACCOUNT_NUMBERS, account.code
        assert account.is_posting == (account.kind != TemplateAccountKind.HEADER)
