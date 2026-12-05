import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.models.direct_receipt import DirectReceipt
from app.schemas.direct_receipts import DirectReceiptCancel, DirectReceiptCreate, DirectReceiptOut
from app.services.audit import record_audit_event
from app.services.direct_receipts import (
    DirectReceiptNotFoundError,
    cancel_direct_receipt,
    create_direct_receipt,
    get_direct_receipt,
    list_direct_receipts,
)

router = APIRouter(prefix="/direct-receipts", tags=["accounting"])
# The receiving side of direct expenditures; by default the same roles.
_MANAGE = require_permission(Permission.ACCOUNTING_RECEIVABLES_MANAGE)


@router.get("", response_model=list[DirectReceiptOut])
def list_receipts(
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[DirectReceipt]:
    return list_direct_receipts(db, org_id=claims.org_id)


@router.post("", response_model=DirectReceiptOut, status_code=status.HTTP_201_CREATED)
def create_receipt(
    body: DirectReceiptCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> DirectReceipt:
    try:
        receipt = create_direct_receipt(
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
        action="direct_receipt.create",
        entity_type="direct_receipt",
        entity_id=receipt.id,
        metadata={
            "amount_minor": receipt.amount_minor,
            "vat_minor": receipt.vat_minor,
            "total_minor": receipt.total_minor,
            "payment_method": receipt.payment_method,
            "income_category_id": str(receipt.income_category_id),
            "revenue_account_code": receipt.revenue_account_code,
            "payment_account_code": receipt.payment_account_code,
            "journal_entry_id": str(receipt.journal_entry_id),
        },
    )
    return receipt


@router.post("/{receipt_id}/cancel", response_model=DirectReceiptOut)
def cancel_receipt(
    receipt_id: uuid.UUID,
    body: DirectReceiptCancel,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> DirectReceipt:
    try:
        receipt = get_direct_receipt(db, org_id=claims.org_id, receipt_id=receipt_id)
        cancelled = cancel_direct_receipt(
            db, receipt, reason=body.reason, actor_account_id=claims.account_id
        )
    except DirectReceiptNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="direct_receipt.cancel",
        entity_type="direct_receipt",
        entity_id=cancelled.id,
        metadata={
            "reason": cancelled.cancellation_reason,
            "total_minor": cancelled.total_minor,
            "journal_entry_id": str(cancelled.journal_entry_id),
            "reversal_journal_entry_id": str(cancelled.reversal_journal_entry_id),
        },
    )
    return cancelled
