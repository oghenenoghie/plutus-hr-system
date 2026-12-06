import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.accounting.numbering import CATEGORY_RANGES, CATEGORY_TYPE, AccountCategory
from app.domain.permissions import Permission
from app.models.accounting_settings import AccountingSettings
from app.models.chart_account import AccountType
from app.schemas.accounting_settings import (
    AccountingSettingsOut,
    AccountingSettingsUpdate,
    AccountNumberRangeOut,
    AccountNumberRangesUpdate,
)
from app.services.accounting_settings import get_accounting_settings, update_accounting_settings
from app.services.audit import record_audit_event
from app.services.chart_accounts import (
    ChartAccountError,
    accounts_outside_ranges,
    numbering_ranges,
    set_numbering_ranges,
)

router = APIRouter(prefix="/accounting-settings", tags=["accounting"])

# Changing what the ledger posts automatically is a financial-control
# decision, so it is narrower than the general accounting roles: a payroll
# manager can read it but not change it.
_CHANGE = require_permission(Permission.ACCOUNTING_SETTINGS_MANAGE)
_VIEW = require_permission(Permission.ACCOUNTING_VIEW)


@router.get("", response_model=AccountingSettingsOut)
def read_accounting_settings(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_VIEW)
) -> AccountingSettings:
    return get_accounting_settings(db, org_id=claims.org_id)


@router.patch("", response_model=AccountingSettingsOut)
def change_accounting_settings(
    body: AccountingSettingsUpdate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> AccountingSettings:
    try:
        settings = update_accounting_settings(
            db,
            org_id=claims.org_id,
            actor_account_id=claims.account_id,
            post_statutory_remittances=body.post_statutory_remittances,
            lock_date=body.lock_date,
            set_lock_date="lock_date" in body.model_fields_set,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="accounting_settings.update",
        entity_type="accounting_settings",
        entity_id=claims.org_id,
        metadata=body.model_dump(mode="json", exclude_unset=True),
    )
    return settings


def _ranges_out(
    db: Session, org_id: uuid.UUID, ranges: dict[AccountCategory, tuple[int, int]]
) -> list[AccountNumberRangeOut]:
    outside = accounts_outside_ranges(db, org_id=org_id, ranges=ranges)
    return [
        AccountNumberRangeOut(
            category=category,
            type=AccountType(CATEGORY_TYPE[category]),
            range_from=ranges[category][0],
            range_to=ranges[category][1],
            default_from=CATEGORY_RANGES[category][0],
            default_to=CATEGORY_RANGES[category][1],
            accounts_outside=len(outside.get(category, [])),
        )
        for category in AccountCategory
    ]


@router.get("/account-number-ranges", response_model=list[AccountNumberRangeOut])
def read_account_number_ranges(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_VIEW)
) -> list[AccountNumberRangeOut]:
    """Every account category's number range (audit A3), with its default."""
    return _ranges_out(db, claims.org_id, numbering_ranges(db, org_id=claims.org_id))


@router.put("/account-number-ranges", response_model=list[AccountNumberRangeOut])
def change_account_number_ranges(
    body: AccountNumberRangesUpdate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_CHANGE),
) -> list[AccountNumberRangeOut]:
    """Move the ranges of the categories sent; the others keep theirs. No
    account is renumbered: the new ranges check numbers given or changed
    from now on."""
    before = numbering_ranges(db, org_id=claims.org_id)
    try:
        ranges = set_numbering_ranges(
            db,
            org_id=claims.org_id,
            ranges={entry.category: (entry.range_from, entry.range_to) for entry in body.ranges},
            actor_account_id=claims.account_id,
        )
    except ChartAccountError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="accounting_settings.account_number_ranges.update",
        entity_type="accounting_settings",
        entity_id=claims.org_id,
        metadata={
            "changes": {
                category.value: {"from": list(before[category]), "to": list(ranges[category])}
                for category in AccountCategory
                if before[category] != ranges[category]
            }
        },
    )
    return _ranges_out(db, claims.org_id, ranges)
