import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.bank_statement_line import BankStatementLine
from app.models.bank_statement_line_allocation import BankStatementLineAllocation
from app.models.company_bank_account import CompanyBankAccount
from app.models.ledger import LedgerEntry
from app.services.accounting_period_management import enforce_period_open
from app.services.accounting_periods import PeriodLockedError
from app.services.bank_reconciliation_sessions import ensure_statement_line_editable


def allocate_statement_line(
    db: Session,
    *,
    line_id: uuid.UUID,
    bank_account: CompanyBankAccount,
    allocations: list[tuple[uuid.UUID, int]],
    actor_account_id: uuid.UUID | None,
) -> BankStatementLine:
    """Atomically allocate a statement line across ledger entries.

    Each allocation must fully consume one ledger entry; allocations must
    exactly equal the signed statement amount. A ledger entry can be used once.
    """
    if not allocations:
        raise ValueError("at least one ledger allocation is required")
    if len({entry_id for entry_id, _ in allocations}) != len(allocations):
        raise ValueError("the same ledger entry cannot appear more than once")
    if any(amount == 0 for _, amount in allocations):
        raise ValueError("allocation amounts cannot be zero")

    line = db.scalar(
        select(BankStatementLine)
        .where(
            BankStatementLine.id == line_id,
            BankStatementLine.bank_account_id == bank_account.id,
            BankStatementLine.org_id == bank_account.org_id,
        )
        .with_for_update()
    )
    if line is None:
        raise ValueError("statement line not found")
    existing = list(
        db.scalars(
            select(BankStatementLineAllocation)
            .where(BankStatementLineAllocation.statement_line_id == line.id)
            .with_for_update()
        )
    )
    ensure_statement_line_editable(db, line)
    if existing or line.matched_ledger_entry_id is not None:
        raise ValueError("this statement line is already allocated; unmatch it first")

    if sum(amount for _, amount in allocations) != line.amount_minor:
        raise ValueError("allocation amounts must add up exactly to the statement line amount")

    entries = list(
        db.scalars(
            select(LedgerEntry)
            .where(
                LedgerEntry.id.in_([entry_id for entry_id, _ in allocations]),
                LedgerEntry.org_id == bank_account.org_id,
                LedgerEntry.account == bank_account.chart_account_code,
            )
            .with_for_update()
        )
    )
    by_id = {entry.id: entry for entry in entries}
    if len(by_id) != len(allocations):
        raise ValueError(
            "one or more ledger entries do not belong to this organisation and bank account"
        )

    for entry_id, allocated_minor in allocations:
        entry = by_id[entry_id]
        signed_entry_amount = entry.debit_minor - entry.credit_minor
        if allocated_minor != signed_entry_amount:
            raise ValueError(
                f"allocation for ledger entry {entry_id} must equal its signed ledger amount "
                f"({signed_entry_amount})"
            )
        try:
            enforce_period_open(db, org_id=bank_account.org_id, entry_date=line.statement_date)
        except PeriodLockedError as exc:
            raise ValueError(str(exc)) from exc
        db.add(
            BankStatementLineAllocation(
                org_id=bank_account.org_id,
                statement_line_id=line.id,
                ledger_entry_id=entry.id,
                allocated_minor=allocated_minor,
                created_by=actor_account_id,
            )
        )

    # Preserve the legacy field for old clients only for a one-to-one match.
    line.matched_ledger_entry_id = allocations[0][0] if len(allocations) == 1 else None
    db.add(line)
    db.flush()
    return line
