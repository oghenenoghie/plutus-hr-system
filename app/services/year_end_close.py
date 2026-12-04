"""Year-end close (ACCOUNTING_IMPLEMENTATION_AUDIT.md Phase 15).

Closing a fiscal year posts one closing journal, dated the year's last day,
that moves every revenue and expense account's balance for the year to the
account mapped as retained earnings. Until a year is closed, the balance
sheet shows its profit as the on-the-fly "Profit and Loss Reserve"; the
closing journal zeroes those accounts, so afterwards the profit sits in
retained earnings and the reserve covers only profit not yet closed. Profit
and loss figures leave closing journals and their reversals out
(posting.excludes_year_end_close), so a closed year still reports what it
earned and spent.

Every period of the year must be closed first, so nothing can be posted into
the year while its closing journal is worked out or after it is posted. A
closed period refuses postings (the posting guard and a database trigger), so
the closing journal is posted with the year's last period opened for it
alone, inside the same transaction: no other session ever sees that period
open. While the close stands, none of the year's periods can be reopened
(accounting_period_management.reopen_period).

Reopening the year reverses the closing journal through reverse_journal, the
same way, and leaves every period closed as it was before the close. To post
an adjustment, reopen the period it belongs to, close it again, then close
the year again.

One standing close per organisation and year: a closing journal's source
event is "year_end_close:FY<year>:<n>", n counting that year's closes, so a
year closed, reopened and closed again gets a fresh event, and the unique
index on journal source events refuses a duplicate.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.domain.accounting.posting_rules import PostingLine
from app.models.accounting_period import AccountingPeriod
from app.models.chart_account import AccountType, ChartAccount
from app.models.journal_entry import JournalEntry, JournalSourceType
from app.services.financial_statements import profit_and_loss_balances
from app.services.posting import post_journal, reverse_journal
from app.services.posting_account_mappings import resolve_posting_account_code

RETAINED_EARNINGS_ROLE = "RETAINED_EARNINGS"
RETAINED_EARNINGS_CODE = "retained_earnings"


class FiscalYearNotFoundError(ValueError):
    """The fiscal year has no accounting periods."""


@dataclass(frozen=True)
class FiscalYearStatus:
    fiscal_year: int
    start_date: date
    end_date: date
    period_count: int
    closed_period_count: int
    closed: bool
    closing_journal_id: uuid.UUID | None


def _event_prefix(fiscal_year: int) -> str:
    return f"year_end_close:FY{fiscal_year}:"


def _year_periods(
    db: Session, *, org_id: uuid.UUID, fiscal_year: int, lock: bool = False
) -> list[AccountingPeriod]:
    """The year's periods in order. With `lock`, every one is locked for
    the transaction, so a concurrent period reopen or second close waits."""
    stmt = (
        select(AccountingPeriod)
        .where(AccountingPeriod.org_id == org_id, AccountingPeriod.fiscal_year == fiscal_year)
        .order_by(AccountingPeriod.period_number)
    )
    if lock:
        stmt = stmt.with_for_update()
    periods = list(db.scalars(stmt))
    if not periods:
        raise FiscalYearNotFoundError(
            f"fiscal year {fiscal_year} has no accounting periods: generate them first"
        )
    return periods


def standing_closing_journal(
    db: Session, *, org_id: uuid.UUID, fiscal_year: int
) -> JournalEntry | None:
    """The year's closing journal, unless it has been reversed."""
    reversal = aliased(JournalEntry)
    return db.scalar(
        select(JournalEntry)
        .where(
            JournalEntry.org_id == org_id,
            JournalEntry.source_type == JournalSourceType.YEAR_END_CLOSE,
            JournalEntry.source_event.startswith(_event_prefix(fiscal_year), autoescape=True),
            ~select(reversal.id).where(reversal.reversal_of_id == JournalEntry.id).exists(),
        )
        .order_by(JournalEntry.created_at.desc())
        .limit(1)
    )


def _status(
    db: Session, *, org_id: uuid.UUID, fiscal_year: int, periods: list[AccountingPeriod]
) -> FiscalYearStatus:
    journal = standing_closing_journal(db, org_id=org_id, fiscal_year=fiscal_year)
    return FiscalYearStatus(
        fiscal_year=fiscal_year,
        start_date=periods[0].start_date,
        end_date=periods[-1].end_date,
        period_count=len(periods),
        closed_period_count=sum(1 for period in periods if period.status == "closed"),
        closed=journal is not None,
        closing_journal_id=journal.id if journal else None,
    )


def fiscal_year_status(db: Session, *, org_id: uuid.UUID, fiscal_year: int) -> FiscalYearStatus:
    periods = _year_periods(db, org_id=org_id, fiscal_year=fiscal_year)
    return _status(db, org_id=org_id, fiscal_year=fiscal_year, periods=periods)


def _retained_earnings_code(db: Session, *, org_id: uuid.UUID) -> str:
    code = resolve_posting_account_code(
        db, org_id=org_id, role=RETAINED_EARNINGS_ROLE, fallback_code=RETAINED_EARNINGS_CODE
    )
    account = db.scalar(
        select(ChartAccount).where(ChartAccount.org_id == org_id, ChartAccount.code == code)
    )
    if (
        account is None
        or not account.is_active
        or not account.is_posting
        or account.type != AccountType.EQUITY
    ):
        raise ValueError(
            "no retained earnings account: map Retained earnings to an active equity account "
            "in posting account mappings, or add an equity account with code "
            f"{RETAINED_EARNINGS_CODE!r}"
        )
    return code


def _closing_lines(
    db: Session, *, org_id: uuid.UUID, start: date, end: date, retained_earnings: str
) -> tuple[list[PostingLine], int]:
    """The lines that zero each revenue and expense account for the year,
    with the difference (the year's profit, or loss) to retained earnings."""
    lines: list[PostingLine] = []
    profit = 0
    for account, balance in profit_and_loss_balances(
        db, org_id=org_id, from_date=start, to_date=end
    ):
        if account.type == AccountType.REVENUE:
            profit += balance
            # A credit balance is cleared with a debit, a debit balance with a credit.
            debit, credit = (balance, 0) if balance > 0 else (0, -balance)
        else:
            profit -= balance
            debit, credit = (0, balance) if balance > 0 else (-balance, 0)
        lines.append(PostingLine(account=account.code, debit_minor=debit, credit_minor=credit))
    if profit > 0:
        lines.append(PostingLine(account=retained_earnings, debit_minor=0, credit_minor=profit))
    elif profit < 0:
        lines.append(PostingLine(account=retained_earnings, debit_minor=-profit, credit_minor=0))
    return lines, profit


@contextmanager
def _open_for_this_posting(db: Session, period: AccountingPeriod) -> Iterator[None]:
    """Opens a closed period for one posting inside the caller's transaction
    and closes it again; closed_at and closed_by are left as they were. The
    year's periods are locked, so no other session can post meanwhile, and
    none sees the period open."""
    if period.status != "closed":
        yield
        return
    period.status = "open"
    db.flush()
    try:
        yield
    finally:
        # Reset even on failure, so a caller that commits anyway can't
        # leave the period open.
        period.status = "closed"
    db.flush()


def close_fiscal_year(
    db: Session, *, org_id: uuid.UUID, fiscal_year: int, actor_account_id: uuid.UUID
) -> tuple[FiscalYearStatus, int]:
    """Posts the year's closing journal. Returns the year's new status and
    its profit (negative for a loss). Raises FiscalYearNotFoundError if the
    year has no periods, and ValueError if it is already closed, if any of
    its periods is still open, if there is no retained earnings account, if
    it has no revenue or expense balances to close, or if the posting guard
    refuses the year's last day (a lock date on or after it)."""
    periods = _year_periods(db, org_id=org_id, fiscal_year=fiscal_year, lock=True)
    if standing_closing_journal(db, org_id=org_id, fiscal_year=fiscal_year) is not None:
        raise ValueError(f"fiscal year {fiscal_year} is already closed")
    still_open = [period.name for period in periods if period.status != "closed"]
    if still_open:
        raise ValueError(
            f"close every period of fiscal year {fiscal_year} first; still open: "
            + ", ".join(still_open)
        )

    last = periods[-1]
    retained_earnings = _retained_earnings_code(db, org_id=org_id)
    lines, profit = _closing_lines(
        db,
        org_id=org_id,
        start=periods[0].start_date,
        end=last.end_date,
        retained_earnings=retained_earnings,
    )
    if not lines:
        raise ValueError(f"fiscal year {fiscal_year} has no revenue or expense balances to close")

    earlier_closes = db.scalar(
        select(func.count())
        .select_from(JournalEntry)
        .where(
            JournalEntry.org_id == org_id,
            JournalEntry.source_type == JournalSourceType.YEAR_END_CLOSE,
            JournalEntry.source_event.startswith(_event_prefix(fiscal_year), autoescape=True),
        )
    )
    with _open_for_this_posting(db, last):
        post_journal(
            db,
            org_id=org_id,
            entry_date=last.end_date,
            source_type=JournalSourceType.YEAR_END_CLOSE,
            source_id=last.id,
            source_event=f"{_event_prefix(fiscal_year)}{(earlier_closes or 0) + 1}",
            description=(
                f"Year-end close {fiscal_year}: revenue and expenses to retained earnings"
            ),
            lines=lines,
            reference=f"FY{fiscal_year}",
            actor_account_id=actor_account_id,
            # The lines come from the chart itself and must zero every
            # revenue and expense account, including ones deactivated since
            # they were posted to; retained earnings is checked above.
            validate_chart=False,
        )
    return _status(db, org_id=org_id, fiscal_year=fiscal_year, periods=periods), profit


def reopen_fiscal_year(
    db: Session,
    *,
    org_id: uuid.UUID,
    fiscal_year: int,
    actor_account_id: uuid.UUID,
    reason: str,
) -> tuple[FiscalYearStatus, JournalEntry]:
    """Reverses the year's closing journal, dated the same day, and returns
    the year's new status and the reversal. Every period stays closed.
    Raises FiscalYearNotFoundError if the year has no periods, and
    ValueError if the reason is too short, if the year isn't closed, or if
    the posting guard refuses the year's last day."""
    clean_reason = reason.strip()
    if len(clean_reason) < 5:
        raise ValueError("a reopening reason of at least 5 characters is required")
    periods = _year_periods(db, org_id=org_id, fiscal_year=fiscal_year, lock=True)
    journal = standing_closing_journal(db, org_id=org_id, fiscal_year=fiscal_year)
    if journal is None:
        raise ValueError(f"fiscal year {fiscal_year} is not closed")

    with _open_for_this_posting(db, periods[-1]):
        reversal = reverse_journal(
            db,
            org_id=org_id,
            journal_id=journal.id,
            reversal_date=journal.entry_date,
            reason=f"Fiscal year {fiscal_year} reopened: {clean_reason}",
            actor_account_id=actor_account_id,
        )
    return _status(db, org_id=org_id, fiscal_year=fiscal_year, periods=periods), reversal
