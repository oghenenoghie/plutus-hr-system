import uuid
from datetime import datetime

from pydantic import BaseModel, Field, computed_field, field_validator

from app.domain.accounting.chart_template import TemplateAccountKind
from app.domain.accounting.numbering import CATEGORY_LABELS, AccountCategory
from app.models.chart_account import AccountType


class ChartAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    type: AccountType
    # Where the account is reported; defaults to the usual place for its type
    # (an expense is an overhead unless it's put under cost of sales).
    category: AccountCategory | None = None
    # Four digits in the category's range; the next free one when left out.
    account_number: str | None = Field(default=None, max_length=20)
    # The key ledger lines post to; made from the number when left out.
    code: str | None = Field(default=None, max_length=64)
    parent_id: uuid.UUID | None = None
    is_posting: bool = True


class ChartAccountUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None
    # Renumbering or moving category; the code never changes (audit A2).
    account_number: str | None = Field(default=None, max_length=20)
    category: AccountCategory | None = None


class ChartAccountOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    parent_id: uuid.UUID | None
    level: int
    is_posting: bool
    code: str
    account_number: str
    category: AccountCategory
    name: str
    type: AccountType
    is_system: bool
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS[self.category]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def statement(self) -> str:
        """Which statement the account is reported on."""
        if self.type in (AccountType.REVENUE, AccountType.EXPENSE):
            return "profit_and_loss"
        return "balance_sheet"


class NextAccountNumberOut(BaseModel):
    category: AccountCategory
    account_number: str
    range_from: int
    range_to: int


class NumberingRange(BaseModel):
    category: AccountCategory
    range_from: int
    range_to: int


class NumberingRangeOut(NumberingRange):
    type: AccountType
    default_from: int
    default_to: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS[self.category]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_default(self) -> bool:
        return (self.range_from, self.range_to) == (self.default_from, self.default_to)


class NumberingRangesUpdate(BaseModel):
    # The categories to move; any category left out keeps its range. Send a
    # category's default range to put it back.
    ranges: list[NumberingRange] = Field(min_length=1)

    @field_validator("ranges")
    @classmethod
    def _one_per_category(cls, ranges: list[NumberingRange]) -> list[NumberingRange]:
        categories = [entry.category for entry in ranges]
        if len(set(categories)) != len(categories):
            raise ValueError("each category can appear only once")
        return ranges


class TemplateAccountOut(BaseModel):
    account_number: str
    name: str
    type: AccountType
    category: AccountCategory
    is_posting: bool
    code: str
    kind: TemplateAccountKind
    note: str | None
    in_chart: bool
    number_in_use_by: str | None
    in_range: bool

    @computed_field  # type: ignore[prop-decorator]
    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS[self.category]


class ChartTemplateOut(BaseModel):
    review_status: str
    review_note: str
    accounts: list[TemplateAccountOut]
