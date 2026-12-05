import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field, model_validator

from app.models.expense import ExpensePaymentMethod, ExpenseStatus


class ExpenseCreate(BaseModel):
    """accounting_category_id picks one of the organisation's active
    expenditure categories. category (free text, what older clients send) is
    still accepted when it names one of them, ignoring case; in an
    organisation with no expenditure categories, any text is accepted."""

    accounting_category_id: uuid.UUID | None = None
    category: str | None = Field(default=None, max_length=120)
    description: str
    amount_minor: int
    expense_date: date
    receipt_url: str | None = None
    payment_method: ExpensePaymentMethod = ExpensePaymentMethod.REIMBURSEMENT

    @model_validator(mode="after")
    def require_a_category(self) -> "ExpenseCreate":
        if self.accounting_category_id is None and not (self.category and self.category.strip()):
            raise ValueError("choose an expense category")
        return self


class ExpenseOut(BaseModel):
    id: uuid.UUID
    employee_id: uuid.UUID
    category: str
    accounting_category_id: uuid.UUID | None
    description: str
    amount_minor: int
    expense_date: date
    receipt_url: str | None
    payment_method: ExpensePaymentMethod
    status: ExpenseStatus
    created_at: datetime
    decided_at: datetime | None
    reimbursed_at: datetime | None

    model_config = {"from_attributes": True}


class ExpensePolicyLimitUpsert(BaseModel):
    max_amount_minor: int


class ExpensePolicyLimitOut(BaseModel):
    id: uuid.UUID
    category: str
    accounting_category_id: uuid.UUID | None
    max_amount_minor: int
    created_at: datetime

    model_config = {"from_attributes": True}


class ExpenseCategoryOption(BaseModel):
    """An active expenditure category an expense claim can be filed under."""

    id: uuid.UUID
    code: str
    name: str

    model_config = {"from_attributes": True}
