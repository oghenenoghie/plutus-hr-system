import calendar
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accounting_period import AccountingPeriod
from app.models.accounting_settings import AccountingSettings
from app.services.accounting_periods import PeriodLockedError
from app.services.year_end_close import standing_closing_journal


def generate_periods(
    db: Session,
    *,
    org_id: uuid.UUID,
    fiscal_year: int,
    start_month: int = 1,
) -> list[AccountingPeriod]:
    if not 1 <= start_month <= 12:
        raise ValueError("start_month must be between 1 and 12")
    existing = db.scalar(
        select(AccountingPeriod.id)
        .where(
            AccountingPeriod.org_id == org_id,
            AccountingPeriod.fiscal_year == fiscal_year,
        )
        .limit(1)
    )
    if existing is not None:
        raise ValueError(f"fiscal year {fiscal_year} already has accounting periods")
    periods: list[AccountingPeriod] = []
    for index in range(12):
        absolute_month = start_month - 1 + index
        year = fiscal_year + absolute_month // 12
        month = absolute_month % 12 + 1
        start_date = date(year, month, 1)
        end_date = date(year, month, calendar.monthrange(year, month)[1])
        period = AccountingPeriod(
            org_id=org_id,
            fiscal_year=fiscal_year,
            period_number=index + 1,
            name=f"{year}-{month:02d}",
            start_date=start_date,
            end_date=end_date,
            status="open",
        )
        overlapping = db.scalar(
            select(AccountingPeriod.id).where(
                AccountingPeriod.org_id == org_id,
                AccountingPeriod.start_date <= end_date,
                AccountingPeriod.end_date >= start_date,
            )
        )
        if overlapping is not None:
            raise ValueError("generated accounting periods overlap an existing period")
        db.add(period)
        periods.append(period)
    db.flush()
    return periods


def list_periods(
    db: Session, *, org_id: uuid.UUID, fiscal_year: int | None = None
) -> list[AccountingPeriod]:
    stmt = select(AccountingPeriod).where(AccountingPeriod.org_id == org_id)
    if fiscal_year is not None:
        stmt = stmt.where(AccountingPeriod.fiscal_year == fiscal_year)
    return list(
        db.scalars(stmt.order_by(AccountingPeriod.fiscal_year, AccountingPeriod.period_number))
    )


def close_period(
    db: Session, *, org_id: uuid.UUID, period_id: uuid.UUID, actor_account_id: uuid.UUID
) -> AccountingPeriod:
    period = db.scalar(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period_id, AccountingPeriod.org_id == org_id)
        .with_for_update()
    )
    if period is None:
        raise ValueError("accounting period not found")
    if period.status == "closed":
        raise ValueError("accounting period is already closed")
    period.status = "closed"
    period.closed_at = datetime.now(UTC)
    period.closed_by = actor_account_id
    db.add(period)
    db.flush()
    return period


def reopen_period(
    db: Session,
    *,
    org_id: uuid.UUID,
    period_id: uuid.UUID,
    actor_account_id: uuid.UUID,
    reason: str,
) -> AccountingPeriod:
    """Reopens a closed period. Refused while its fiscal year's year-end
    close stands: a posting into the reopened period would escape the
    closing journal. Reopen the fiscal year first."""
    clean_reason = reason.strip()
    if len(clean_reason) < 5:
        raise ValueError("a reopening reason of at least 5 characters is required")
    period = db.scalar(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period_id, AccountingPeriod.org_id == org_id)
        .with_for_update()
    )
    if period is None:
        raise ValueError("accounting period not found")
    if period.status != "closed":
        raise ValueError("only a closed accounting period can be reopened")
    if standing_closing_journal(db, org_id=org_id, fiscal_year=period.fiscal_year) is not None:
        raise ValueError(
            f"fiscal year {period.fiscal_year} has been closed: reopen the fiscal year first"
        )
    period.status = "open"
    period.reopened_at = datetime.now(UTC)
    period.reopened_by = actor_account_id
    period.reopen_reason = clean_reason
    db.add(period)
    db.flush()
    return period


def enforce_period_open(db: Session, *, org_id: uuid.UUID, entry_date: date) -> None:
    period = db.scalar(
        select(AccountingPeriod).where(
            AccountingPeriod.org_id == org_id,
            AccountingPeriod.start_date <= entry_date,
            AccountingPeriod.end_date >= entry_date,
        )
    )
    if period is not None and period.status == "closed":
        raise PeriodLockedError(
            f"{entry_date.isoformat()} is in closed accounting period {period.name}"
        )
    lock_date = db.scalar(
        select(AccountingSettings.lock_date).where(AccountingSettings.org_id == org_id)
    )
    if lock_date is not None and entry_date <= lock_date:
        raise PeriodLockedError(
            f"{entry_date.isoformat()} is in a locked period: the books are locked up to "
            f"{lock_date.isoformat()}"
        )
