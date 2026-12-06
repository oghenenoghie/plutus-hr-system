import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field, model_validator


class DirectExpenditureCreate(BaseModel):
    expense_account_id: uuid.UUID
    accounting_category_id: uuid.UUID | None = None
    department_id: uuid.UUID | None = None
    payment_method: str = Field(pattern="^(cash|bank)$")
    bank_account_id: uuid.UUID | None = None
    category: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=500)
    payee: str | None = Field(default=None, max_length=255)
    reference: str | None = Field(default=None, max_length=100)
    amount_minor: int = Field(gt=0)
    expenditure_date: date

    @model_validator(mode="after")
    def validate_payment_account(self) -> "DirectExpenditureCreate":
        if self.payment_method == "bank" and self.bank_account_id is None:
            raise ValueError("select a company bank account for bank payments")
        if self.payment_method == "cash" and self.bank_account_id is not None:
            raise ValueError("cash payments must not include a bank account")
        return self


class DirectExpenditureOut(BaseModel):
    id: uuid.UUID
    expense_account_id: uuid.UUID
    accounting_category_id: uuid.UUID | None
    department_id: uuid.UUID | None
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
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}
