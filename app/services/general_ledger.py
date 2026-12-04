import uuid
from collections import defaultdict
from datetime import date

from sqlalchemy import ColumnElement, Date, cast, func, select
from sqlalchemy.orm import Session

from app.models.chart_account import AccountType, ChartAccount
from app.models.journal_entry import JournalEntry
from app.models.ledger import LedgerEntry
from app.schemas.general_ledger import (
    AccountLedgerLine,
    AccountLedgerOut,
    JournalEntryLineCreate,
    JournalEntryOut,
    LedgerEntryOut,
    TrialBalanceGroup,
    TrialBalanceLine,
    TrialBalanceReport,
)
from app.services.accounting_periods import require_open_period
from app.services.jurisdiction import organisation_currency
from app.services.posting import today_lagos


def _chart_accounts_by_code(db: Session, *, org_id: uuid.UUID) -> dict[str, ChartAccount]:
    accounts = db.scalars(select(ChartAccount).where(ChartAccount.org_id == org_id))
    return {account.code: account for account in accounts}


def list_ledger_entries(
    db: Session,
    *,
    org_id: uuid.UUID,
    account: str | None = None,
    pay_run_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[LedgerEntryOut]:
    stmt = select(LedgerEntry).order_by(LedgerEntry.created_at.desc())
    if account is not None:
        stmt = stmt.where(LedgerEntry.account == account)
    if pay_run_id is not None:
        stmt = stmt.where(LedgerEntry.pay_run_id == pay_run_id)
    if department_id is not None:
        stmt = stmt.where(LedgerEntry.department_id == department_id)
    if from_date is not None:
        stmt = stmt.where(LedgerEntry.created_at >= from_date)
    if to_date is not None:
        stmt = stmt.where(LedgerEntry.created_at < to_date)

    accounts_by_code = _chart_accounts_by_code(db, org_id=org_id)
    entries = []
    for entry in db.scalars(stmt):
        chart_account = accounts_by_code.get(entry.account)
        entries.append(
            LedgerEntryOut(
                **{
                    field: getattr(entry, field)
                    for field in (
                        "id",
                        "org_id",
                        "journal_entry_id",
                        "pay_run_id",
                        "employee_id",
                        "department_id",
                        "account",
                        "debit_minor",
                        "credit_minor",
                        "description",
                        "created_at",
                    )
                },
                account_name=chart_account.name if chart_account else None,
            )
        )
    return entries


def _accounting_date() -> ColumnElement[date]:
    """A ledger line's accounting date: its journal's entry date, or for
    lines from before journals carried one, the day they were posted. The
    same rule as the financial statements."""
    return func.coalesce(JournalEntry.entry_date, cast(LedgerEntry.created_at, Date))


def trial_balance(
    db: Session, *, org_id: uuid.UUID, as_of: date | None = None
) -> list[TrialBalanceLine]:
    """Debits, credits and balance per account posted to, by accounting date
    up to and including `as_of` (everything when None)."""
    stmt = (
        select(
            LedgerEntry.account,
            func.coalesce(func.sum(LedgerEntry.debit_minor), 0),
            func.coalesce(func.sum(LedgerEntry.credit_minor), 0),
        )
        .outerjoin(JournalEntry, JournalEntry.id == LedgerEntry.journal_entry_id)
        .where(LedgerEntry.org_id == org_id)
        .group_by(LedgerEntry.account)
    )
    if as_of is not None:
        stmt = stmt.where(_accounting_date() <= as_of)
    totals = {account: (int(debit), int(credit)) for account, debit, credit in db.execute(stmt)}

    accounts_by_code = _chart_accounts_by_code(db, org_id=org_id)
    lines = []
    for code, (total_debit, total_credit) in sorted(totals.items()):
        chart_account = accounts_by_code.get(code)
        lines.append(
            TrialBalanceLine(
                account=code,
                account_name=chart_account.name if chart_account else None,
                account_type=chart_account.type if chart_account else None,
                total_debit_minor=total_debit,
                total_credit_minor=total_credit,
                balance_minor=total_debit - total_credit,
            )
        )
    return lines


_TYPE_ORDER = [
    AccountType.ASSET,
    AccountType.LIABILITY,
    AccountType.EQUITY,
    AccountType.REVENUE,
    AccountType.EXPENSE,
    None,
]


def trial_balance_report(
    db: Session, *, org_id: uuid.UUID, as_of: date | None = None
) -> TrialBalanceReport:
    """The trial balance grouped by account type (accounts outside the chart
    last), with total debits, total credits and whether they agree."""
    lines = trial_balance(db, org_id=org_id, as_of=as_of)
    by_type: dict[AccountType | None, list[TrialBalanceLine]] = defaultdict(list)
    for line in lines:
        by_type[line.account_type].append(line)
    groups = [
        TrialBalanceGroup(
            account_type=account_type,
            lines=by_type[account_type],
            total_debit_minor=sum(line.total_debit_minor for line in by_type[account_type]),
            total_credit_minor=sum(line.total_credit_minor for line in by_type[account_type]),
        )
        for account_type in _TYPE_ORDER
        if by_type.get(account_type)
    ]
    total_debit = sum(line.total_debit_minor for line in lines)
    total_credit = sum(line.total_credit_minor for line in lines)
    return TrialBalanceReport(
        as_of=as_of,
        groups=groups,
        total_debit_minor=total_debit,
        total_credit_minor=total_credit,
        difference_minor=total_debit - total_credit,
        balanced=total_debit == total_credit,
    )


def post_manual_journal_entry(
    db: Session,
    *,
    org_id: uuid.UUID,
    description: str,
    lines: list[JournalEntryLineCreate],
) -> list[LedgerEntryOut]:
    if len(lines) < 2:
        raise ValueError("a journal entry needs at least two lines")
    # These lines carry no accounting date of their own: reports date them
    # by created_at, i.e. today.
    require_open_period(db, org_id=org_id, entry_date=today_lagos())

    accounts_by_code = _chart_accounts_by_code(db, org_id=org_id)
    total_debit = 0
    total_credit = 0
    for line in lines:
        if line.account_code not in accounts_by_code:
            raise ValueError(f"unknown account code: {line.account_code}")
        if line.debit_minor < 0 or line.credit_minor < 0:
            raise ValueError("amounts cannot be negative")
        if (line.debit_minor > 0) == (line.credit_minor > 0):
            raise ValueError(
                f"line for {line.account_code} must be either a debit or a credit, not both/neither"
            )
        total_debit += line.debit_minor
        total_credit += line.credit_minor

    if total_debit != total_credit:
        raise ValueError(f"entry does not balance: debits {total_debit} != credits {total_credit}")

    journal_entry_id = uuid.uuid4()
    entries = []
    for line in lines:
        entry = LedgerEntry(
            org_id=org_id,
            journal_entry_id=journal_entry_id,
            account=line.account_code,
            debit_minor=line.debit_minor,
            credit_minor=line.credit_minor,
            description=line.description or description,
        )
        db.add(entry)
        entries.append(entry)
    db.flush()

    return [
        LedgerEntryOut(
            id=entry.id,
            org_id=entry.org_id,
            journal_entry_id=entry.journal_entry_id,
            pay_run_id=entry.pay_run_id,
            employee_id=entry.employee_id,
            department_id=entry.department_id,
            account=entry.account,
            account_name=accounts_by_code[entry.account].name,
            debit_minor=entry.debit_minor,
            credit_minor=entry.credit_minor,
            description=entry.description,
            created_at=entry.created_at,
        )
        for entry in entries
    ]


def get_journal(db: Session, *, org_id: uuid.UUID, journal_entry_id: uuid.UUID) -> JournalEntryOut:
    """One journal with its lines. Journals posted before headers existed
    have lines but no header row, so those are reported as `legacy` with the
    date/description of their earliest line rather than 404ing."""
    lines = list(
        db.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.journal_entry_id == journal_entry_id)
            .order_by(LedgerEntry.created_at, LedgerEntry.id)
        )
    )
    if not lines:
        raise ValueError("journal not found")
    accounts_by_code = _chart_accounts_by_code(db, org_id=org_id)
    line_out = [
        LedgerEntryOut(
            id=line.id,
            org_id=line.org_id,
            journal_entry_id=line.journal_entry_id,
            pay_run_id=line.pay_run_id,
            employee_id=line.employee_id,
            department_id=line.department_id,
            account=line.account,
            account_name=accounts_by_code[line.account].name
            if line.account in accounts_by_code
            else None,
            debit_minor=line.debit_minor,
            credit_minor=line.credit_minor,
            description=line.description,
            created_at=line.created_at,
        )
        for line in lines
    ]
    header = db.get(JournalEntry, journal_entry_id)
    if header is None:
        first = lines[0]
        return JournalEntryOut(
            id=journal_entry_id,
            entry_date=first.created_at.date(),
            source_type="legacy",
            source_id=None,
            source_event="unheadered",
            reference=None,
            description=first.description or "",
            # Headerless lines (bills, invoices and manual journals post
            # these) are in the organisation's own currency.
            currency=organisation_currency(db, org_id),
            reversal_of_id=None,
            reversal_reason=None,
            created_by=None,
            created_at=first.created_at,
            lines=line_out,
        )
    return JournalEntryOut(
        id=header.id,
        entry_date=header.entry_date,
        source_type=header.source_type.value,
        source_id=header.source_id,
        source_event=header.source_event,
        reference=header.reference,
        description=header.description,
        currency=header.currency,
        reversal_of_id=header.reversal_of_id,
        reversal_reason=header.reversal_reason,
        created_by=header.created_by,
        created_at=header.created_at,
        lines=line_out,
    )


def account_ledger(
    db: Session,
    *,
    org_id: uuid.UUID,
    account_code: str,
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = 500,
) -> AccountLedgerOut:
    """Return a chronological account ledger with a brought-forward balance."""
    if limit < 1 or limit > 1000:
        raise ValueError("limit must be between 1 and 1000")
    account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.org_id == org_id,
            ChartAccount.code == account_code,
        )
    )
    if account is None:
        raise ValueError("account not found")

    effective_date = func.coalesce(
        JournalEntry.entry_date, cast(func.timezone("Africa/Lagos", LedgerEntry.created_at), Date)
    )
    base = (
        select(
            LedgerEntry,
            effective_date.label("entry_date"),
            JournalEntry.source_type,
            JournalEntry.source_event,
            JournalEntry.reference,
        )
        .outerjoin(
            JournalEntry,
            (JournalEntry.id == LedgerEntry.journal_entry_id)
            & (JournalEntry.org_id == LedgerEntry.org_id),
        )
        .where(LedgerEntry.org_id == org_id, LedgerEntry.account == account_code)
    )
    if to_date is not None:
        base = base.where(effective_date <= to_date)

    opening_balance = 0
    if from_date is not None:
        opening_balance = int(
            db.scalar(
                select(
                    func.coalesce(func.sum(LedgerEntry.debit_minor - LedgerEntry.credit_minor), 0)
                )
                .select_from(LedgerEntry)
                .outerjoin(
                    JournalEntry,
                    (JournalEntry.id == LedgerEntry.journal_entry_id)
                    & (JournalEntry.org_id == LedgerEntry.org_id),
                )
                .where(
                    LedgerEntry.org_id == org_id,
                    LedgerEntry.account == account_code,
                    effective_date < from_date,
                )
            )
            or 0
        )
        base = base.where(effective_date >= from_date)

    rows = list(
        db.execute(
            base.order_by(effective_date, LedgerEntry.created_at, LedgerEntry.id).limit(limit + 1)
        )
    )
    truncated = len(rows) > limit
    rows = rows[:limit]
    running = opening_balance
    entries = []
    for line, entry_day, source_type, source_event, reference in rows:
        running += line.debit_minor - line.credit_minor
        entries.append(
            AccountLedgerLine(
                id=line.id,
                journal_entry_id=line.journal_entry_id,
                entry_date=entry_day,
                source_type=source_type.value if source_type is not None else "legacy",
                source_event=source_event or "unheadered",
                reference=reference,
                description=line.description,
                debit_minor=line.debit_minor,
                credit_minor=line.credit_minor,
                running_balance_minor=running,
                created_at=line.created_at,
            )
        )
    return AccountLedgerOut(
        account=account.code,
        account_name=account.name,
        account_number=account.account_number,
        account_type=account.type,
        from_date=from_date,
        to_date=to_date,
        opening_balance_minor=opening_balance,
        closing_balance_minor=running,
        entries=entries,
        truncated=truncated,
    )
