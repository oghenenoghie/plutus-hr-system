import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.bank_statement_allocation import BankStatementAllocation
from app.models.bank_statement_line import BankStatementLine
from app.models.chart_account import ChartAccount
from app.models.company_bank_account import CompanyBankAccount
from app.models.ledger import LedgerEntry
from app.schemas.company_bank_account import (
    BankStatementLineCreate,
    BankStatementLineOut,
    ReconciliationSummaryOut,
)
from app.schemas.general_ledger import LedgerEntryOut
from app.services.accounting_periods import require_open_period


def create_statement_line(
    db: Session, bank_account: CompanyBankAccount, body: BankStatementLineCreate
) -> BankStatementLine:
    if body.amount_minor == 0:
        raise ValueError("amount_minor cannot be zero")
    require_open_period(db, org_id=bank_account.org_id, entry_date=body.statement_date)
    line = BankStatementLine(
        org_id=bank_account.org_id,
        bank_account_id=bank_account.id,
        statement_date=body.statement_date,
        description=body.description,
        amount_minor=body.amount_minor,
    )
    db.add(line)
    db.flush()
    return line


def list_statement_lines(db: Session, bank_account: CompanyBankAccount) -> list[BankStatementLine]:
    return list(
        db.scalars(
            select(BankStatementLine)
            .where(BankStatementLine.bank_account_id == bank_account.id)
            .order_by(BankStatementLine.statement_date.desc())
        )
    )


def _allocations_for_line(db: Session, line: BankStatementLine) -> list[BankStatementAllocation]:
    return list(
        db.scalars(
            select(BankStatementAllocation).where(
                BankStatementAllocation.org_id == line.org_id,
                BankStatementAllocation.statement_line_id == line.id,
            )
        )
    )


def _validate_allocation_candidates(
    db: Session,
    line: BankStatementLine,
    bank_account: CompanyBankAccount,
    ledger_entry_ids: list[uuid.UUID],
) -> list[tuple[LedgerEntry, int]]:
    if not ledger_entry_ids:
        raise ValueError("select at least one ledger entry")
    if len(ledger_entry_ids) != len(set(ledger_entry_ids)):
        raise ValueError("a ledger entry cannot be selected more than once")
    if line.matched_ledger_entry_id is not None or _allocations_for_line(db, line):
        raise ValueError("this statement line is already matched")

    candidates: list[tuple[LedgerEntry, int]] = []
    for entry_id in ledger_entry_ids:
        entry = db.get(LedgerEntry, entry_id)
        if entry is None or entry.org_id != bank_account.org_id:
            raise ValueError("ledger entry not found")
        if entry.account != bank_account.chart_account_code:
            raise ValueError(
                f"ledger entry is on {entry.account!r}, not this account's {bank_account.chart_account_code!r}"
            )
        allocated_entry_id = db.scalar(
            select(BankStatementAllocation.id).where(
                BankStatementAllocation.ledger_entry_id == entry_id
            )
        )
        if allocated_entry_id is not None:
            raise ValueError(
                "a selected ledger entry is already allocated to another statement line"
            )
        legacy_match = db.scalar(
            select(BankStatementLine.id).where(
                BankStatementLine.matched_ledger_entry_id == entry_id
            )
        )
        if legacy_match is not None:
            raise ValueError(
                "a selected ledger entry is already matched to another statement line"
            )
        amount = entry.debit_minor - entry.credit_minor
        if amount == 0 or (amount > 0) != (line.amount_minor > 0):
            raise ValueError(
                "all selected ledger entries must have the same direction as the statement line"
            )
        candidates.append((entry, amount))

    allocated_total = sum(amount for _, amount in candidates)
    if allocated_total != line.amount_minor:
        raise ValueError(
            f"allocation total {allocated_total} does not equal statement amount {line.amount_minor}"
        )
    return candidates


def split_match_line(
    db: Session,
    line: BankStatementLine,
    bank_account: CompanyBankAccount,
    *,
    ledger_entry_ids: list[uuid.UUID],
    matched_by: uuid.UUID | None,
) -> BankStatementLine:
    require_open_period(db, org_id=line.org_id, entry_date=line.statement_date)
    candidates = _validate_allocation_candidates(db, line, bank_account, ledger_entry_ids)
    db.add_all(
        BankStatementAllocation(
            org_id=line.org_id,
            statement_line_id=line.id,
            ledger_entry_id=entry.id,
            amount_minor=amount,
            created_by=matched_by,
        )
        for entry, amount in candidates
    )
    # Keep the legacy field populated for one-to-one clients; split matches
    # are represented only by allocation rows.
    line.matched_ledger_entry_id = candidates[0][0].id if len(candidates) == 1 else None
    db.add(line)
    db.flush()
    return line


def match_line(
    db: Session,
    line: BankStatementLine,
    bank_account: CompanyBankAccount,
    *,
    ledger_entry_id: uuid.UUID,
) -> BankStatementLine:
    return split_match_line(
        db,
        line,
        bank_account,
        ledger_entry_ids=[ledger_entry_id],
        matched_by=None,
    )


def unmatch_line(db: Session, line: BankStatementLine) -> BankStatementLine:
    require_open_period(db, org_id=line.org_id, entry_date=line.statement_date)
    db.execute(
        delete(BankStatementAllocation).where(
            BankStatementAllocation.org_id == line.org_id,
            BankStatementAllocation.statement_line_id == line.id,
        )
    )
    line.matched_ledger_entry_id = None
    db.add(line)
    db.flush()
    return line


def reconciliation_summary(
    db: Session, bank_account: CompanyBankAccount
) -> ReconciliationSummaryOut:
    statement_lines = list_statement_lines(db, bank_account)
    bank_balance_minor = sum(line.amount_minor for line in statement_lines)
    allocations = list(
        db.scalars(
            select(BankStatementAllocation).where(
                BankStatementAllocation.org_id == bank_account.org_id,
                BankStatementAllocation.statement_line_id.in_(
                    [line.id for line in statement_lines]
                ) if statement_lines else BankStatementAllocation.statement_line_id.is_(None),
            )
        )
    )
    allocated_line_ids = {allocation.statement_line_id for allocation in allocations}
    unmatched_statement_lines = [
        BankStatementLineOut.model_validate(line)
        for line in statement_lines
        if line.matched_ledger_entry_id is None and line.id not in allocated_line_ids
    ]

    ledger_entries = list(
        db.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.org_id == bank_account.org_id)
            .where(LedgerEntry.account == bank_account.chart_account_code)
            .order_by(LedgerEntry.created_at.desc())
        )
    )
    ledger_balance_minor = sum(entry.debit_minor - entry.credit_minor for entry in ledger_entries)
    matched_entry_ids = {
        allocation.ledger_entry_id for allocation in allocations
    } | {
        line.matched_ledger_entry_id
        for line in statement_lines
        if line.matched_ledger_entry_id is not None
    }
    chart_account = db.scalar(
        select(ChartAccount).where(
            ChartAccount.org_id == bank_account.org_id,
            ChartAccount.code == bank_account.chart_account_code,
        )
    )
    unmatched_ledger_entries = [
        LedgerEntryOut(
            id=entry.id,
            org_id=entry.org_id,
            journal_entry_id=entry.journal_entry_id,
            pay_run_id=entry.pay_run_id,
            employee_id=entry.employee_id,
            department_id=entry.department_id,
            account=entry.account,
            account_name=chart_account.name if chart_account else None,
            debit_minor=entry.debit_minor,
            credit_minor=entry.credit_minor,
            description=entry.description,
            created_at=entry.created_at,
        )
        for entry in ledger_entries
        if entry.id not in matched_entry_ids
    ]
    return ReconciliationSummaryOut(
        bank_account_id=bank_account.id,
        bank_balance_minor=bank_balance_minor,
        ledger_balance_minor=ledger_balance_minor,
        difference_minor=bank_balance_minor - ledger_balance_minor,
        unmatched_statement_lines=unmatched_statement_lines,
        unmatched_ledger_entries=unmatched_ledger_entries,
    )
