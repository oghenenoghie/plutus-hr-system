import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.models.company_bank_account import CompanyBankAccount
from app.models.membership import Role
from app.models.statutory_liability import StatutoryLiability
from app.schemas.statutory_liabilities import AnnualItfRequest, RemitRequest, StatutoryLiabilityOut
from app.services.audit import record_audit_event
from app.services.jurisdiction import rules_for_organisation
from app.services.statutory_liability import (
    generate_annual_itf_liability,
    mark_liability_filed,
    mark_liability_remitted,
)

router = APIRouter(prefix="/statutory-liabilities", tags=["statutory-liabilities"])

_MANAGE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT)
_VIEW = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT, Role.AUDITOR)


def _get_or_404(db: Session, liability_id: uuid.UUID) -> StatutoryLiability:
    liability = db.get(StatutoryLiability, liability_id)
    if liability is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="liability not found")
    return liability


@router.get("", response_model=list[StatutoryLiabilityOut])
def list_liabilities(
    db: Session = Depends(get_tenant_db), _claims: TokenClaims = Depends(_VIEW)
) -> list[StatutoryLiability]:
    return list(db.scalars(select(StatutoryLiability).order_by(StatutoryLiability.due_date)))


@router.post("/itf/annual", response_model=StatutoryLiabilityOut | None)
def create_annual_itf_liability(
    body: AnnualItfRequest,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> StatutoryLiability | None:
    if body.year < 2000 or body.year > 2100:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="year is out of range"
        )
    if body.annual_payroll_minor < 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="annual payroll cannot be negative",
        )
    try:
        rules = rules_for_organisation(db, claims.org_id, date(body.year, 12, 31))
        liability = generate_annual_itf_liability(
            db,
            org_id=claims.org_id,
            year=body.year,
            annual_payroll_minor=body.annual_payroll_minor,
            rule=rules,
            qualifies=body.qualifies,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if liability is not None:
        db.flush()
        record_audit_event(
            db,
            org_id=claims.org_id,
            account_id=claims.account_id,
            role=claims.role,
            action="statutory_liability.itf_accrue",
            entity_type="statutory_liability",
            entity_id=liability.id,
            metadata={
                "year": body.year,
                "annual_payroll_minor": body.annual_payroll_minor,
                "amount_minor": liability.amount_minor,
                "qualifies": body.qualifies,
            },
        )
    return liability


@router.post("/{liability_id}/file", response_model=StatutoryLiabilityOut)
def file_liability(
    liability_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> StatutoryLiability:
    liability = _get_or_404(db, liability_id)
    try:
        mark_liability_filed(db, liability)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="statutory_liability.file",
        entity_type="statutory_liability",
        entity_id=liability.id,
        metadata={"scheme": liability.scheme.value},
    )
    return liability


@router.post("/{liability_id}/remit", response_model=StatutoryLiabilityOut)
def remit_liability(
    liability_id: uuid.UUID,
    body: RemitRequest,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> StatutoryLiability:
    liability = _get_or_404(db, liability_id)
    try:
        bank_account = (
            db.get(CompanyBankAccount, body.bank_account_id)
            if body.bank_account_id is not None
            else None
        )
        if body.bank_account_id is not None and (
            bank_account is None or bank_account.org_id != claims.org_id
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="bank account not found"
            )
        mark_liability_remitted(
            db,
            liability,
            reference=body.reference,
            actor_account_id=claims.account_id,
            cash_account_code=bank_account.chart_account_code if bank_account else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="statutory_liability.remit",
        entity_type="statutory_liability",
        entity_id=liability.id,
        metadata={
            "scheme": liability.scheme.value,
            "reference": body.reference,
            "bank_account_id": str(body.bank_account_id) if body.bank_account_id else None,
            "journal_entry_id": (
                str(liability.remittance_journal_id) if liability.remittance_journal_id else None
            ),
        },
    )
    return liability
