import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.models.direct_expenditure import DirectExpenditure
from app.models.membership import Role
from app.schemas.direct_expenditures import DirectExpenditureCreate, DirectExpenditureOut
from app.services.audit import record_audit_event
from app.services.direct_expenditures import create_direct_expenditure, list_direct_expenditures

router = APIRouter(prefix="/direct-expenditures", tags=["accounting"])
_MANAGE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT)


@router.get("", response_model=list[DirectExpenditureOut])
def list_expenditures(
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[DirectExpenditure]:
    return list_direct_expenditures(db, org_id=claims.org_id)


@router.post("", response_model=DirectExpenditureOut, status_code=status.HTTP_201_CREATED)
def create_expenditure(
    body: DirectExpenditureCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> DirectExpenditure:
    try:
        expenditure = create_direct_expenditure(
            db,
            org_id=claims.org_id,
            actor_account_id=claims.account_id,
            **body.model_dump(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="direct_expenditure.create_and_pay",
        entity_type="direct_expenditure",
        entity_id=expenditure.id,
        metadata={
            "amount_minor": expenditure.amount_minor,
            "payment_method": expenditure.payment_method,
            "expense_account_code": expenditure.expense_account_code,
            "payment_account_code": expenditure.payment_account_code,
        },
    )
    return expenditure
