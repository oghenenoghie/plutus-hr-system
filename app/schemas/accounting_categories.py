import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


CategoryType = Literal["income", "expenditure"]


class AccountingCategoryCreate(BaseModel):
    category_type: CategoryType
    code: str = Field(min_length=2, max_length=32, pattern=r"^[A-Z0-9][A-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    chart_account_id: uuid.UUID


class AccountingCategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    chart_account_id: uuid.UUID | None = None
    is_active: bool | None = None


class AccountingCategoryOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    category_type: CategoryType
    code: str
    name: str
    description: str | None
    chart_account_id: uuid.UUID
    chart_account_code: str
    chart_account_number: str
    chart_account_name: str
    is_active: bool
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
