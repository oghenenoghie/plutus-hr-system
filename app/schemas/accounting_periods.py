import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class AccountingPeriodGenerate(BaseModel):
    fiscal_year: int = Field(ge=2000, le=2200)
    start_month: int = Field(default=1, ge=1, le=12)


class AccountingPeriodReopen(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class AccountingPeriodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    fiscal_year: int
    period_number: int
    name: str
    start_date: date
    end_date: date
    status: str
    closed_at: datetime | None
    closed_by: uuid.UUID | None
    reopened_at: datetime | None
    reopened_by: uuid.UUID | None
    reopen_reason: str | None
    created_at: datetime
    updated_at: datetime


class FiscalYearReopen(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class FiscalYearStatusOut(BaseModel):
    """A fiscal year's year-end close state. closed means its closing
    journal stands (closing_journal_id); a year can be closed only once
    every one of its periods is (closed_period_count == period_count)."""

    model_config = ConfigDict(from_attributes=True)

    fiscal_year: int
    start_date: date
    end_date: date
    period_count: int
    closed_period_count: int
    closed: bool
    closing_journal_id: uuid.UUID | None


class FiscalYearCloseOut(FiscalYearStatusOut):
    """The status after a year-end close, with the profit it moved to
    retained earnings (negative for a loss)."""

    profit_minor: int
