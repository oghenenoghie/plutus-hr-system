import uuid

import pytest
from pydantic import ValidationError

from app.schemas.accounting_categories import AccountingCategoryCreate


@pytest.mark.parametrize(
    ("category_type", "code"),
    [("income", "INC-001"), ("expenditure", "EXP-042")],
)
def test_accounting_category_accepts_type_specific_code(category_type: str, code: str) -> None:
    body = AccountingCategoryCreate(
        category_type=category_type,
        code=code,
        name="Test category",
        chart_account_id=uuid.uuid4(),
    )
    assert body.code == code


@pytest.mark.parametrize(
    ("category_type", "code"),
    [("income", "EXP-001"), ("expenditure", "INC-042"), ("income", "INC-1")],
)
def test_accounting_category_rejects_wrong_or_malformed_code(
    category_type: str, code: str
) -> None:
    with pytest.raises(ValidationError):
        AccountingCategoryCreate(
            category_type=category_type,
            code=code,
            name="Test category",
            chart_account_id=uuid.uuid4(),
        )
