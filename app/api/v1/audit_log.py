import uuid
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.models.audit_log import AuditLog
from app.models.membership import Role
from app.schemas.audit import AuditLogOut

router = APIRouter(prefix="/audit-log", tags=["audit-log"])

# Read-only router — widened from Super-Admin-only to include Auditor per
# the Security & Access spec (an auditor must be able to see the audit
# trail without being able to write to anything).
_MANAGE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT, Role.AUDITOR)

# Nigeria is UTC+1 all year. A fixed offset, like app/services/posting.py,
# so the Windows desktop build needs no time zone database.
_LAGOS = timezone(timedelta(hours=1))


def _start_of_day(day: date) -> datetime:
    """Midnight at the start of `day`, Nigeria time: the dates people pick
    are Lagos calendar days, while created_at is stored in UTC."""
    return datetime.combine(day, time.min, tzinfo=_LAGOS)


@router.get("", response_model=list[AuditLogOut])
def list_audit_log(
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    action: str | None = None,
    account_id: uuid.UUID | None = Query(
        default=None, description="Only events recorded by this login (the actor)."
    ),
    from_date: date | None = Query(
        default=None, description="Events on or after this day, Nigeria time."
    ),
    to_date: date | None = Query(
        default=None, description="Events on or before this day, Nigeria time."
    ),
    limit: int = Query(default=100, le=500, gt=0),
    offset: int = Query(
        default=0, ge=0, description="Skip this many events, for the next page of results."
    ),
) -> list[AuditLog]:
    """Most recent first. Page through results by raising `offset` by
    `limit`; a page shorter than `limit` is the last one."""
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="from_date cannot be after to_date",
        )
    # id breaks ties between events recorded in the same instant, so pages
    # never repeat or skip a row.
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if entity_type is not None:
        query = query.where(AuditLog.entity_type == entity_type)
    if entity_id is not None:
        query = query.where(AuditLog.entity_id == entity_id)
    if action is not None:
        query = query.where(AuditLog.action == action)
    if account_id is not None:
        query = query.where(AuditLog.account_id == account_id)
    if from_date is not None:
        query = query.where(AuditLog.created_at >= _start_of_day(from_date))
    if to_date is not None:
        query = query.where(AuditLog.created_at < _start_of_day(to_date + timedelta(days=1)))
    return list(db.scalars(query.offset(offset).limit(limit)))
