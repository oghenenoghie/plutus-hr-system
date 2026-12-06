from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.schemas.posting_account_mappings import (
    PostingAccountMappingOut,
    PostingAccountMappingUpdate,
)
from app.services.audit import record_audit_event
from app.services.posting_account_mappings import list_mappings, update_mapping

router = APIRouter(prefix="/posting-account-mappings", tags=["accounting"])
_VIEW = require_permission(Permission.ACCOUNTING_VIEW)
_CHANGE = require_permission(Permission.ACCOUNTING_SETTINGS_MANAGE)


@router.get("", response_model=list[PostingAccountMappingOut])
def get_posting_account_mappings(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_VIEW)
) -> list[PostingAccountMappingOut]:
    return list_mappings(db, org_id=claims.org_id)


@router.put("/{role}", response_model=PostingAccountMappingOut)
def put_posting_account_mapping(
    role: str,
    body: PostingAccountMappingUpdate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> PostingAccountMappingOut:
    try:
        mapping = update_mapping(
            db,
            org_id=claims.org_id,
            role=role,
            chart_account_id=body.chart_account_id,
            actor_account_id=claims.account_id,
        )
        account = next(
            (item for item in list_mappings(db, org_id=claims.org_id) if item.role == mapping.role),
            None,
        )
        if account is None:
            raise ValueError("mapping could not be loaded after update")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="posting_mapping.update",
        entity_type="posting_account_mapping",
        entity_id=claims.org_id,
        metadata={"role": role, "chart_account_id": str(body.chart_account_id)},
    )
    return account
