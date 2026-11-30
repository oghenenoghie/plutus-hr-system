import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accounting_category import AccountingCategory
from app.models.chart_account import AccountType, ChartAccount
from app.schemas.accounting_categories import (
    AccountingCategoryCreate,
    AccountingCategoryOut,
    AccountingCategoryUpdate,
    CategoryType,
)


def _required_account_type(category_type: str) -> AccountType:
    return AccountType.REVENUE if category_type == "income" else AccountType.EXPENSE


def _account_or_raise(
    db: Session, *, org_id: uuid.UUID, chart_account_id: uuid.UUID, category_type: str
) -> ChartAccount:
    account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == chart_account_id,
            ChartAccount.org_id == org_id,
        )
    )
    if account is None:
        raise ValueError("chart account not found in this organisation")
    if not account.is_active or not account.is_posting:
        raise ValueError("category must map to an active posting account")
    if account.type != _required_account_type(category_type):
        raise ValueError(
            f"{category_type} categories must map to {_required_account_type(category_type).value} accounts"
        )
    return account


def _to_out(category: AccountingCategory, account: ChartAccount) -> AccountingCategoryOut:
    return AccountingCategoryOut(
        id=category.id,
        org_id=category.org_id,
        category_type=cast(CategoryType, category.category_type),
        code=category.code,
        name=category.name,
        description=category.description,
        chart_account_id=account.id,
        chart_account_code=account.code,
        chart_account_number=account.account_number,
        chart_account_name=account.name,
        is_active=category.is_active,
        created_by=category.created_by,
        created_at=category.created_at,
        updated_at=category.updated_at,
    )


def list_categories(
    db: Session, *, org_id: uuid.UUID, category_type: str | None = None
) -> list[AccountingCategoryOut]:
    stmt = (
        select(AccountingCategory, ChartAccount)
        .join(ChartAccount, ChartAccount.id == AccountingCategory.chart_account_id)
        .where(AccountingCategory.org_id == org_id)
        .order_by(AccountingCategory.category_type, AccountingCategory.code)
    )
    if category_type is not None:
        stmt = stmt.where(AccountingCategory.category_type == category_type)
    return [_to_out(category, account) for category, account in db.execute(stmt)]


def create_category(
    db: Session,
    *,
    org_id: uuid.UUID,
    actor_account_id: uuid.UUID,
    body: AccountingCategoryCreate,
) -> AccountingCategoryOut:
    name = body.name.strip()
    if not name:
        raise ValueError("category name cannot be empty")
    account = _account_or_raise(
        db,
        org_id=org_id,
        chart_account_id=body.chart_account_id,
        category_type=body.category_type,
    )
    category = AccountingCategory(
        org_id=org_id,
        category_type=body.category_type,
        code=body.code.strip().upper(),
        name=name,
        description=body.description.strip() if body.description else None,
        chart_account_id=account.id,
        created_by=actor_account_id,
    )
    db.add(category)
    db.flush()
    return _to_out(category, account)


def update_category(
    db: Session,
    *,
    org_id: uuid.UUID,
    category_id: uuid.UUID,
    body: AccountingCategoryUpdate,
) -> AccountingCategoryOut:
    category = db.scalar(
        select(AccountingCategory).where(
            AccountingCategory.id == category_id,
            AccountingCategory.org_id == org_id,
        )
    )
    if category is None:
        raise ValueError("category not found")
    values = body.model_dump(exclude_unset=True)
    account = db.get(ChartAccount, category.chart_account_id)
    if account is None or account.org_id != org_id:
        raise ValueError("mapped chart account no longer exists")
    if "chart_account_id" in values and values["chart_account_id"] is not None:
        account = _account_or_raise(
            db,
            org_id=org_id,
            chart_account_id=values["chart_account_id"],
            category_type=category.category_type,
        )
        category.chart_account_id = account.id
    if "name" in values and values["name"] is not None:
        name = values["name"].strip()
        if not name:
            raise ValueError("category name cannot be empty")
        category.name = name
    if "description" in values:
        category.description = values["description"].strip() if values["description"] else None
    if "is_active" in values and values["is_active"] is not None:
        category.is_active = values["is_active"]
    db.add(category)
    db.flush()
    return _to_out(category, account)


def validate_category_for_document(
    db: Session,
    *,
    org_id: uuid.UUID,
    category_id: uuid.UUID,
    category_type: str,
    account_code: str,
) -> AccountingCategory:
    category = db.scalar(
        select(AccountingCategory).where(
            AccountingCategory.id == category_id,
            AccountingCategory.org_id == org_id,
            AccountingCategory.category_type == category_type,
            AccountingCategory.is_active.is_(True),
        )
    )
    if category is None:
        raise ValueError(f"an active {category_type} category from this organisation is required")
    account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.id == category.chart_account_id,
            ChartAccount.org_id == org_id,
            ChartAccount.is_active.is_(True),
            ChartAccount.is_posting.is_(True),
        )
    )
    if account is None:
        raise ValueError("the category's mapped chart account is unavailable")
    if account.code != account_code:
        raise ValueError("the document account must match the selected category mapping")
    return category
