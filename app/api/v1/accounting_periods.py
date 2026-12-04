from dataclasses import asdict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.models.accounting_period import AccountingPeriod
from app.models.membership import Role
from app.schemas.accounting_periods import (
    AccountingPeriodGenerate,
    AccountingPeriodOut,
    AccountingPeriodReopen,
    FiscalYearCloseOut,
    FiscalYearReopen,
    FiscalYearStatusOut,
)
from app.services.accounting_period_management import (
    close_period,
    generate_periods,
    list_periods,
    reopen_period,
)
from app.services.audit import record_audit_event
from app.services.year_end_close import (
    FiscalYearNotFoundError,
    FiscalYearStatus,
    close_fiscal_year,
    fiscal_year_status,
    reopen_fiscal_year,
)

router = APIRouter(prefix="/accounting-periods", tags=["accounting"])
_CHANGE = require_roles(Role.ADMIN, Role.ACCOUNTANT)
_VIEW = require_roles(Role.ADMIN, Role.ACCOUNTANT, Role.PAYROLL_MANAGER, Role.AUDITOR)


@router.get("", response_model=list[AccountingPeriodOut])
def get_periods(
    fiscal_year: int | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> list[AccountingPeriod]:
    return list_periods(db, org_id=claims.org_id, fiscal_year=fiscal_year)


@router.post(
    "/generate", response_model=list[AccountingPeriodOut], status_code=status.HTTP_201_CREATED
)
def post_generate_periods(
    body: AccountingPeriodGenerate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> list[AccountingPeriod]:
    try:
        periods = generate_periods(
            db, org_id=claims.org_id, fiscal_year=body.fiscal_year, start_month=body.start_month
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="accounting_periods.generate",
        entity_type="accounting_periods",
        entity_id=claims.org_id,
        metadata=body.model_dump(mode="json"),
    )
    return periods


@router.post("/{period_id}/close", response_model=AccountingPeriodOut)
def post_close_period(
    period_id: UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> AccountingPeriod:
    try:
        period = close_period(
            db, org_id=claims.org_id, period_id=period_id, actor_account_id=claims.account_id
        )
    except ValueError as exc:
        code = 404 if str(exc) == "accounting period not found" else 409
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="accounting_period.close",
        entity_type="accounting_period",
        entity_id=period.id,
        metadata={"period_name": period.name},
    )
    return period


@router.post("/{period_id}/reopen", response_model=AccountingPeriodOut)
def post_reopen_period(
    period_id: UUID,
    body: AccountingPeriodReopen,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> AccountingPeriod:
    try:
        period = reopen_period(
            db,
            org_id=claims.org_id,
            period_id=period_id,
            actor_account_id=claims.account_id,
            reason=body.reason,
        )
    except ValueError as exc:
        code = 404 if str(exc) == "accounting period not found" else 409
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="accounting_period.reopen",
        entity_type="accounting_period",
        entity_id=period.id,
        metadata={"period_name": period.name, "reason": body.reason},
    )
    return period


def _fiscal_year_error(exc: ValueError) -> HTTPException:
    code = 404 if isinstance(exc, FiscalYearNotFoundError) else 409
    return HTTPException(status_code=code, detail=str(exc))


@router.get("/fiscal-years/{fiscal_year}", response_model=FiscalYearStatusOut)
def get_fiscal_year(
    fiscal_year: int,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> FiscalYearStatus:
    try:
        return fiscal_year_status(db, org_id=claims.org_id, fiscal_year=fiscal_year)
    except ValueError as exc:
        raise _fiscal_year_error(exc) from exc


@router.post("/fiscal-years/{fiscal_year}/close", response_model=FiscalYearCloseOut)
def post_close_fiscal_year(
    fiscal_year: int,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> FiscalYearCloseOut:
    """Posts the year-end closing journal: revenue and expenses to retained
    earnings. Every period of the year must be closed already."""
    try:
        status_, profit = close_fiscal_year(
            db, org_id=claims.org_id, fiscal_year=fiscal_year, actor_account_id=claims.account_id
        )
    except ValueError as exc:
        raise _fiscal_year_error(exc) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="fiscal_year.close",
        entity_type="fiscal_year",
        entity_id=claims.org_id,
        metadata={
            "fiscal_year": fiscal_year,
            "profit_minor": profit,
            "closing_journal_id": str(status_.closing_journal_id),
        },
    )
    return FiscalYearCloseOut.model_validate({**asdict(status_), "profit_minor": profit})


@router.post("/fiscal-years/{fiscal_year}/reopen", response_model=FiscalYearStatusOut)
def post_reopen_fiscal_year(
    fiscal_year: int,
    body: FiscalYearReopen,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> FiscalYearStatus:
    """Reverses the year's closing journal. Its periods stay closed: reopen
    the one an adjustment belongs to, then close it and the year again."""
    try:
        status_, reversal = reopen_fiscal_year(
            db,
            org_id=claims.org_id,
            fiscal_year=fiscal_year,
            actor_account_id=claims.account_id,
            reason=body.reason,
        )
    except ValueError as exc:
        raise _fiscal_year_error(exc) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="fiscal_year.reopen",
        entity_type="fiscal_year",
        entity_id=claims.org_id,
        metadata={
            "fiscal_year": fiscal_year,
            "reason": body.reason,
            "reversed_journal_id": str(reversal.reversal_of_id),
            "reversal_journal_id": str(reversal.id),
        },
    )
    return status_
