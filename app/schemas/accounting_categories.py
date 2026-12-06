import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

CategoryType = Literal["income", "expenditure"]


class AccountingCategoryCreate(BaseModel):
    category_type: CategoryType
    code: str = Field(min_length=7, max_length=7, pattern=r"^(INC|EXP)-[0-9]{3}$")
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    chart_account_id: uuid.UUID

    @model_validator(mode="after")
    def validate_code_prefix(self) -> "AccountingCategoryCreate":
        expected_prefix = "INC-" if self.category_type == "income" else "EXP-"
        if not self.code.startswith(expected_prefix):
            raise ValueError(
                f"{self.category_type} category codes must start with {expected_prefix}"
            )
        return self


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
