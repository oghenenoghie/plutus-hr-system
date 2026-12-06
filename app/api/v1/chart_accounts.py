import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.accounting.chart_template import REVIEW_NOTE, REVIEW_STATUS
from app.domain.accounting.numbering import AccountCategory
from app.domain.permissions import Permission
from app.models.chart_account import AccountType, ChartAccount
from app.schemas.chart_accounts import (
    ChartAccountCreate,
    ChartAccountOut,
    ChartAccountUpdate,
    ChartTemplateOut,
    NextAccountNumberOut,
    TemplateAccountOut,
)
from app.services.audit import record_audit_event
from app.services.chart_accounts import (
    ChartAccountError,
    chart_template_preview,
    next_account_number,
    numbering_ranges,
    register_chart_account,
    seed_default_chart_of_accounts,
    update_chart_account,
)

router = APIRouter(prefix="/chart-of-accounts", tags=["accounting"])

_MANAGE = require_permission(Permission.ACCOUNTING_MANAGE)
# The proposed default chart is read-only reference data, so anyone who can
# read the accounting settings can preview it.
_VIEW = require_permission(Permission.ACCOUNTING_VIEW)


def _get_account_or_404(db: Session, account_id: uuid.UUID) -> ChartAccount:
    account = db.get(ChartAccount, account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="account not found")
    return account


@router.post("", response_model=ChartAccountOut, status_code=status.HTTP_201_CREATED)
def create_chart_account(
    body: ChartAccountCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> ChartAccount:
    try:
        account = register_chart_account(db, org_id=claims.org_id, **body.model_dump())
    except ChartAccountError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="an account with this code or number already exists",
        ) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="chart_account.create",
        entity_type="chart_account",
        entity_id=account.id,
        metadata={
            "code": account.code,
            "name": account.name,
            "account_number": account.account_number,
        },
    )
    return account


@router.get("/next-number", response_model=NextAccountNumberOut)
def get_next_account_number(
    category: AccountCategory,
    parent_id: uuid.UUID | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> NextAccountNumberOut:
    """The number a new account in this category would get, in the
    organisation's range for it, next to its parent when it has one."""
    try:
        number = next_account_number(
            db, org_id=claims.org_id, category=category, parent_id=parent_id
        )
    except ChartAccountError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    low, high = numbering_ranges(db, org_id=claims.org_id)[category]
    return NextAccountNumberOut(
        category=category, account_number=number, range_from=low, range_to=high
    )


@router.get("/template", response_model=ChartTemplateOut)
def get_chart_template(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_VIEW)
) -> ChartTemplateOut:
    """The audit's proposed default chart (§15.3), pending a qualified
    accountant's review, set against the organisation's own. A preview
    only: there is no route that applies it."""
    return ChartTemplateOut(
        review_status=REVIEW_STATUS,
        review_note=REVIEW_NOTE,
        accounts=[
            TemplateAccountOut(
                account_number=line.account.account_number,
                name=line.account.name,
                type=AccountType(line.account.type),
                category=line.account.category,
                is_posting=line.account.is_posting,
                code=line.account.code,
                kind=line.account.kind,
                note=line.account.note,
                in_chart=line.in_chart,
                number_in_use_by=line.number_in_use_by,
                in_range=line.in_range,
            )
            for line in chart_template_preview(db, org_id=claims.org_id)
        ],
    )


@router.post("/seed-defaults", response_model=list[ChartAccountOut])
def seed_defaults(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_MANAGE)
) -> list[ChartAccount]:
    return seed_default_chart_of_accounts(db, org_id=claims.org_id)


@router.get("", response_model=list[ChartAccountOut])
def list_chart_accounts(
    db: Session = Depends(get_tenant_db), _claims: TokenClaims = Depends(_MANAGE)
) -> list[ChartAccount]:
    return list(db.scalars(select(ChartAccount).order_by(ChartAccount.account_number)))


@router.get("/{account_id}", response_model=ChartAccountOut)
def get_chart_account(
    account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> ChartAccount:
    return _get_account_or_404(db, account_id)


@router.patch("/{account_id}", response_model=ChartAccountOut)
def change_chart_account(
    account_id: uuid.UUID,
    body: ChartAccountUpdate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> ChartAccount:
    account = _get_account_or_404(db, account_id)
    before = {
        "account_number": account.account_number,
        "category": account.category,
        "name": account.name,
        "is_active": account.is_active,
    }
    try:
        account = update_chart_account(db, account, **body.model_dump(exclude_unset=True))
    except ChartAccountError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="an account with this number already exists",
        ) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action=(
            "chart_account.activate"
            if body.is_active is True and before["is_active"] is False
            else "chart_account.deactivate"
            if body.is_active is False and before["is_active"] is True
            else "chart_account.update"
        ),
        entity_type="chart_account",
        entity_id=account.id,
        metadata={
            "changes": body.model_dump(mode="json", exclude_unset=True),
            "before": before,
            "after": {
                "account_number": account.account_number,
                "category": account.category,
                "name": account.name,
                "is_active": account.is_active,
            },
        },
    )
    return account
