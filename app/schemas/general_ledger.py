import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field

from app.models.chart_account import AccountType


class LedgerEntryOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    journal_entry_id: uuid.UUID
    pay_run_id: uuid.UUID | None
    employee_id: uuid.UUID | None
    department_id: uuid.UUID | None
    account: str
    account_name: str | None
    debit_minor: int
    credit_minor: int
    description: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class JournalEntryOut(BaseModel):
    id: uuid.UUID
    entry_date: date
    source_type: str
    source_id: uuid.UUID | None
    source_event: str
    reference: str | None
    description: str
    currency: str
    reversal_of_id: uuid.UUID | None
    reversal_reason: str | None
    # The journal that reversed this one, if any. Derived: headers are
    # append-only, so "reversed" is never a flag on the original.
    reversed_by_id: uuid.UUID | None = None
    created_by: uuid.UUID | None
    created_at: datetime
    lines: list[LedgerEntryOut]

    model_config = {"from_attributes": True}


class TrialBalanceLine(BaseModel):
    account: str
    account_name: str | None
    account_type: AccountType | None
    total_debit_minor: int
    total_credit_minor: int
    balance_minor: int


class TrialBalanceGroup(BaseModel):
    """The accounts of one type. account_type is None for accounts posted
    to that aren't in the chart."""

    account_type: AccountType | None
    lines: list[TrialBalanceLine]
    total_debit_minor: int
    total_credit_minor: int


class TrialBalanceReport(BaseModel):
    """The trial balance as at `as_of` (everything posted when None),
    grouped by account type, with the check that debits equal credits."""

    as_of: date | None
    groups: list[TrialBalanceGroup]
    total_debit_minor: int
    total_credit_minor: int
    difference_minor: int
    balanced: bool


class JournalEntryLineCreate(BaseModel):
    account_code: str
    debit_minor: int = 0
    credit_minor: int = 0
    description: str | None = None


class JournalEntryCreate(BaseModel):
    description: str
    lines: list[JournalEntryLineCreate]


class AccountLedgerLine(BaseModel):
    id: uuid.UUID
    journal_entry_id: uuid.UUID
    entry_date: date
    source_type: str
    source_event: str
    reference: str | None
    description: str | None
    debit_minor: int
    credit_minor: int
    running_balance_minor: int
    created_at: datetime
    reversal_of_id: uuid.UUID | None = None
    reversed_by_id: uuid.UUID | None = None


class AccountLedgerOut(BaseModel):
    account: str
    account_name: str
    account_number: str
    account_type: AccountType
    from_date: date | None
    to_date: date | None
    opening_balance_minor: int
    closing_balance_minor: int
    entries: list[AccountLedgerLine]
    truncated: bool


class JournalReversalCreate(BaseModel):
    """Reverse a manual journal: every line is mirrored on reversal_date
    (today, Nigeria time, when omitted)."""

    reason: str = Field(min_length=1, max_length=500)
    reversal_date: date | None = None
