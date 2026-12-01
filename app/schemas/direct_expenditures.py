import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field


class DirectExpenditureCreate(BaseModel):
    expense_account_id: uuid.UUID
    payment_method: str = Field(pattern="^(cash|bank)$")
    bank_account_id: uuid.UUID | None = None
    category: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=500)
    payee: str | None = Field(default=None, max_length=255)
    reference: str | None = Field(default=None, max_length=100)
    amount_minor: int = Field(gt=0)
    expenditure_date: date


class DirectExpenditureOut(BaseModel):
    id: uuid.UUID
    expense_account_id: uuid.UUID
    bank_account_id: uuid.UUID | None
    expense_account_code: str
    payment_account_code: str
    payment_method: str
    category: str
    description: str
    payee: str | None
    reference: str | None
    amount_minor: int
    expenditure_date: date
    created_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}
