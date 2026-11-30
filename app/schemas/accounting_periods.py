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
