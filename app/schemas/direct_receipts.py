import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class DirectReceiptCreate(BaseModel):
    income_category_id: uuid.UUID
    payment_method: str = Field(pattern="^(cash|bank)$")
    bank_account_id: uuid.UUID | None = None
    description: str = Field(min_length=1, max_length=500)
    payer: str | None = Field(default=None, max_length=255)
    reference: str | None = Field(default=None, max_length=100)
    # Net of VAT.
    amount_minor: int = Field(gt=0)
    # Output VAT charged on the income, as entered: no rate is applied.
    vat_minor: int = Field(default=0, ge=0)
    receipt_date: date

    @model_validator(mode="after")
    def validate_payment_account(self) -> "DirectReceiptCreate":
        if self.payment_method == "bank" and self.bank_account_id is None:
            raise ValueError("select the company bank account the money was received into")
        if self.payment_method == "cash" and self.bank_account_id is not None:
            raise ValueError("cash receipts must not include a bank account")
        return self


class DirectReceiptCancel(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class DirectReceiptOut(BaseModel):
    id: uuid.UUID
    income_category_id: uuid.UUID
    category: str
    revenue_account_id: uuid.UUID
    revenue_account_code: str
    bank_account_id: uuid.UUID | None
    payment_account_code: str
    payment_method: str
    description: str
    payer: str | None
    reference: str | None
    amount_minor: int
    vat_minor: int
    total_minor: int
    receipt_date: date
    journal_entry_id: uuid.UUID
    status: Literal["posted", "cancelled"]
    cancelled_at: datetime | None
    cancelled_by: uuid.UUID | None
    cancellation_reason: str | None
    reversal_journal_entry_id: uuid.UUID | None
    created_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}
