import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field, computed_field, field_validator

from app.domain.accounting.numbering import CATEGORY_LABELS, AccountCategory
from app.models.chart_account import AccountType


class AccountingSettingsOut(BaseModel):
    post_statutory_remittances: bool
    lock_date: date | None
    updated_at: datetime | None
    updated_by: uuid.UUID | None

    model_config = {"from_attributes": True}


class AccountingSettingsUpdate(BaseModel):
    # When true, marking a statutory liability remitted also posts
    # Dr <scheme>_payable / Cr cash, going forward only. Switching it on
    # first seeds the default chart of accounts if the org has none.
    post_statutory_remittances: bool | None = None
    # D13: nothing may be posted on or before this day. Send null to clear
    # it; it can't be in the future.
    lock_date: date | None = None


class AccountNumberRange(BaseModel):
    category: AccountCategory
    range_from: int
    range_to: int


class AccountNumberRangeOut(AccountNumberRange):
    type: AccountType
    default_from: int
    default_to: int
    # Accounts in this category numbered outside the range, because they
    # were numbered before it moved. They keep their numbers and keep
    # working; only a new or changed number is checked against the range.
    accounts_outside: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS[self.category]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_default(self) -> bool:
        return (self.range_from, self.range_to) == (self.default_from, self.default_to)


class AccountNumberRangesUpdate(BaseModel):
    # The categories to move; any category left out keeps its range. Send a
    # category's default range to put it back.
    ranges: list[AccountNumberRange] = Field(min_length=1)

    @field_validator("ranges")
    @classmethod
    def _one_per_category(cls, ranges: list[AccountNumberRange]) -> list[AccountNumberRange]:
        categories = [entry.category for entry in ranges]
        if len(set(categories)) != len(categories):
            raise ValueError("each category can appear only once")
        return ranges
