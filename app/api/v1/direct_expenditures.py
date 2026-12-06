import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_claims, get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.models.approval import ApprovalRequestType
from app.models.direct_expenditure import DirectExpenditure
from app.schemas.direct_expenditures import DirectExpenditureCreate, DirectExpenditureOut
from app.services import approvals
from app.services.audit import record_audit_event
from app.services.direct_expenditures import (
    approve_direct_expenditure,
    create_direct_expenditure,
    list_direct_expenditures,
)

router = APIRouter(prefix="/direct-expenditures", tags=["accounting"])
_MANAGE = require_permission(Permission.ACCOUNTING_PAYABLES_MANAGE)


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
    approvals.get_or_create_instance(
        db,
        org_id=claims.org_id,
        request_type=ApprovalRequestType.DIRECT_EXPENDITURE,
        request_id=expenditure.id,
        requester_employee_id=None,
        requester_account_id=claims.account_id,
    )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="direct_expenditure.submit_for_approval",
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


def _get_expenditure_or_404(
    db: Session, expenditure_id: uuid.UUID, org_id: uuid.UUID
) -> DirectExpenditure:
    expenditure = db.get(DirectExpenditure, expenditure_id)
    if expenditure is None or expenditure.org_id != org_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="direct expenditure not found"
        )
    return expenditure


@router.post("/{expenditure_id}/approve", response_model=DirectExpenditureOut)
def approve_expenditure(
    expenditure_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(get_current_claims),
) -> DirectExpenditure:
    expenditure = _get_expenditure_or_404(db, expenditure_id, claims.org_id)
    try:
        instance, is_final = approvals.decide(
            db,
            claims=claims,
            request_type=ApprovalRequestType.DIRECT_EXPENDITURE,
            request_id=expenditure.id,
            requester_employee_id=None,
            requester_account_id=expenditure.created_by,
            approve=True,
        )
        if is_final:
            approve_direct_expenditure(
                db,
                expenditure=expenditure,
                org_id=claims.org_id,
                actor_account_id=claims.account_id,
            )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="direct_expenditure.approve",
        entity_type="direct_expenditure",
        entity_id=expenditure.id,
        metadata={"approval_status": instance.status.value},
    )
    return expenditure


@router.post("/{expenditure_id}/reject", response_model=DirectExpenditureOut)
def reject_expenditure(
    expenditure_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(get_current_claims),
) -> DirectExpenditure:
    expenditure = _get_expenditure_or_404(db, expenditure_id, claims.org_id)
    try:
        instance, _ = approvals.decide(
            db,
            claims=claims,
            request_type=ApprovalRequestType.DIRECT_EXPENDITURE,
            request_id=expenditure.id,
            requester_employee_id=None,
            requester_account_id=expenditure.created_by,
            approve=False,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    expenditure.status = "rejected"
    db.add(expenditure)
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="direct_expenditure.reject",
        entity_type="direct_expenditure",
        entity_id=expenditure.id,
        metadata={"approval_status": instance.status.value},
    )
    return expenditure
