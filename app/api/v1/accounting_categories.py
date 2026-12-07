from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.schemas.accounting_categories import (
    AccountingCategoryCreate,
    AccountingCategoryOut,
    AccountingCategoryUpdate,
)
from app.services.accounting_categories import create_category, list_categories, update_category
from app.services.audit import record_audit_event

router = APIRouter(prefix="/accounting-categories", tags=["accounting"])
# Anyone who keeps the books can read the catalogue (documents pick from it),
# but changing it is an accounting-settings change.
_READ = require_permission(Permission.ACCOUNTING_MANAGE)
_MANAGE = require_permission(Permission.ACCOUNTING_SETTINGS_MANAGE)


@router.get("", response_model=list[AccountingCategoryOut])
def get_categories(
    category_type: str | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_READ),
) -> list[AccountingCategoryOut]:
    if category_type not in (None, "income", "expenditure"):
        raise HTTPException(status_code=400, detail="category_type must be income or expenditure")
    return list_categories(db, org_id=claims.org_id, category_type=category_type)


@router.post("", response_model=AccountingCategoryOut, status_code=status.HTTP_201_CREATED)
def post_category(
    body: AccountingCategoryCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> AccountingCategoryOut:
    try:
        category = create_category(
            db, org_id=claims.org_id, actor_account_id=claims.account_id, body=body
        )
        record_audit_event(
            db,
            org_id=claims.org_id,
            account_id=claims.account_id,
            role=claims.role,
            action="accounting_category.create",
            entity_type="accounting_category",
            entity_id=category.id,
            metadata={"category_type": category.category_type, "code": category.code},
        )
        return category
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="category code or name already exists") from exc


@router.patch("/{category_id}", response_model=AccountingCategoryOut)
def patch_category(
    category_id: UUID,
    body: AccountingCategoryUpdate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> AccountingCategoryOut:
    try:
        category = update_category(db, org_id=claims.org_id, category_id=category_id, body=body)
        record_audit_event(
            db,
            org_id=claims.org_id,
            account_id=claims.account_id,
            role=claims.role,
            action="accounting_category.update",
            entity_type="accounting_category",
            entity_id=category.id,
            metadata=body.model_dump(mode="json", exclude_unset=True),
        )
        return category
    except ValueError as exc:
        code = 404 if str(exc) == "category not found" else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="category name already exists") from exc
