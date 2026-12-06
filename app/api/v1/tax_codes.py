"""Tax codes (audit Phase 10): a catalogue of VAT and withholding-tax codes,
each pointing at where its rate is kept rather than holding one. Read with
accounting.view; created and deactivated with tax.settings.manage, the key
that changes the organisation's tax settings. Bills and invoices use the organisation's selected tax codes."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.schemas.tax_codes import TaxCodeCreate, TaxCodeOptionsOut, TaxCodeOut, TaxCodeRateOut
from app.services.audit import record_audit_event
from app.services.tax_codes import (
    TaxCodeConflict,
    TaxCodeNotFound,
    create_tax_code,
    deactivate_tax_code,
    list_tax_codes,
    tax_code_options,
    tax_code_rate,
)

router = APIRouter(prefix="/tax-codes", tags=["accounting"])
_VIEW = require_permission(Permission.ACCOUNTING_VIEW)
_MANAGE = require_permission(Permission.TAX_SETTINGS_MANAGE)


@router.get("", response_model=list[TaxCodeOut])
def get_tax_codes(
    active: bool | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> list[TaxCodeOut]:
    return list_tax_codes(db, org_id=claims.org_id, active=active)


@router.get("/options", response_model=TaxCodeOptionsOut)
def get_tax_code_options(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_VIEW)
) -> TaxCodeOptionsOut:
    return tax_code_options(db, org_id=claims.org_id)


@router.post("", response_model=TaxCodeOut, status_code=status.HTTP_201_CREATED)
def post_tax_code(
    body: TaxCodeCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> TaxCodeOut:
    try:
        code = create_tax_code(
            db, org_id=claims.org_id, actor_account_id=claims.account_id, body=body
        )
    except TaxCodeConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="tax code or name already exists"
        ) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="tax_code.create",
        entity_type="tax_code",
        entity_id=code.id,
        metadata={
            "code": code.code,
            "kind": code.kind,
            "treatment": code.treatment,
            "rule_category": code.rule_category,
        },
    )
    return code


@router.post("/{tax_code_id}/deactivate", response_model=TaxCodeOut)
def post_tax_code_deactivate(
    tax_code_id: UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> TaxCodeOut:
    try:
        code = deactivate_tax_code(
            db, org_id=claims.org_id, tax_code_id=tax_code_id, actor_account_id=claims.account_id
        )
    except TaxCodeNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except TaxCodeConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="tax_code.deactivate",
        entity_type="tax_code",
        entity_id=code.id,
        metadata={"code": code.code},
    )
    return code


@router.get("/{tax_code_id}/rate", response_model=TaxCodeRateOut)
def get_tax_code_rate(
    tax_code_id: UUID,
    on: date | None = None,
    country: str | None = Query(default=None, min_length=2, max_length=2),
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> TaxCodeRateOut:
    """The rate the code carries in a country (the organisation's unless
    given) on a date (today unless given), with where it comes from, or the
    reason there's no sourced rate."""
    try:
        return tax_code_rate(
            db, org_id=claims.org_id, tax_code_id=tax_code_id, on=on, country_code=country
        )
    except TaxCodeNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
