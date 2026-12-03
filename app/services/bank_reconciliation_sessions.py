import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.bank_reconciliation_session import BankReconciliationSession
from app.models.bank_statement_line import BankStatementLine
from app.models.bank_statement_line_allocation import BankStatementLineAllocation
from app.models.company_bank_account import CompanyBankAccount
from app.models.payroll_statement_allocation import PayrollStatementAllocation


def _lock_bank_account(db: Session, bank_account_id: uuid.UUID, org_id: uuid.UUID) -> None:
    db.scalar(
        select(CompanyBankAccount.id)
        .where(
            CompanyBankAccount.id == bank_account_id,
            CompanyBankAccount.org_id == org_id,
        )
        .with_for_update()
    )


def ensure_statement_date_editable(
    db: Session, bank_account: CompanyBankAccount, statement_date: date
) -> None:
    _lock_bank_account(db, bank_account.id, bank_account.org_id)
    locked = db.scalar(
        select(BankReconciliationSession.id)
        .where(
            BankReconciliationSession.org_id == bank_account.org_id,
            BankReconciliationSession.bank_account_id == bank_account.id,
            BankReconciliationSession.status == "completed",
            BankReconciliationSession.statement_start_date <= statement_date,
            BankReconciliationSession.statement_end_date >= statement_date,
        )
        .limit(1)
    )
    if locked is not None:
        raise ValueError("this statement date belongs to a completed reconciliation and is locked")


def ensure_statement_line_editable(db: Session, line: BankStatementLine) -> None:
    _lock_bank_account(db, line.bank_account_id, line.org_id)
    locked = db.scalar(
        select(BankReconciliationSession.id)
        .where(
            BankReconciliationSession.org_id == line.org_id,
            BankReconciliationSession.bank_account_id == line.bank_account_id,
            BankReconciliationSession.status == "completed",
            BankReconciliationSession.statement_start_date <= line.statement_date,
            BankReconciliationSession.statement_end_date >= line.statement_date,
        )
        .limit(1)
    )
    if locked is not None:
        raise ValueError("this statement line belongs to a completed reconciliation and is locked")


def create_reconciliation_session(
    db: Session,
    bank_account: CompanyBankAccount,
    *,
    start_date: date,
    end_date: date,
    opening_balance_minor: int,
    closing_balance_minor: int,
) -> BankReconciliationSession:
    _lock_bank_account(db, bank_account.id, bank_account.org_id)
    if start_date > end_date:
        raise ValueError("statement start date must be on or before end date")
    overlap = db.scalar(
        select(BankReconciliationSession.id)
        .where(
            BankReconciliationSession.org_id == bank_account.org_id,
            BankReconciliationSession.bank_account_id == bank_account.id,
            BankReconciliationSession.statement_start_date <= end_date,
            BankReconciliationSession.statement_end_date >= start_date,
        )
        .limit(1)
    )
    if overlap is not None:
        raise ValueError("a reconciliation session already covers part of this statement period")
    session = BankReconciliationSession(
        org_id=bank_account.org_id,
        bank_account_id=bank_account.id,
        statement_start_date=start_date,
        statement_end_date=end_date,
        opening_balance_minor=opening_balance_minor,
        closing_balance_minor=closing_balance_minor,
        status="open",
    )
    db.add(session)
    db.flush()
    return session


def complete_reconciliation_session(
    db: Session,
    bank_account: CompanyBankAccount,
    *,
    session_id: uuid.UUID,
    actor_account_id: uuid.UUID,
) -> BankReconciliationSession:
    _lock_bank_account(db, bank_account.id, bank_account.org_id)
    session = db.scalar(
        select(BankReconciliationSession)
        .where(
            BankReconciliationSession.id == session_id,
            BankReconciliationSession.org_id == bank_account.org_id,
            BankReconciliationSession.bank_account_id == bank_account.id,
        )
        .with_for_update()
    )
    if session is None:
        raise ValueError("reconciliation session not found")
    if session.status == "completed":
        raise ValueError("reconciliation session is already completed")
    lines = list(
        db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.org_id == bank_account.org_id,
                BankStatementLine.bank_account_id == bank_account.id,
                BankStatementLine.statement_date >= session.statement_start_date,
                BankStatementLine.statement_date <= session.statement_end_date,
            )
        )
    )
    line_ids = [line.id for line in lines]
    allocated_ids = set()
    if line_ids:
        allocated_ids = set(
            db.scalars(
                select(BankStatementLineAllocation.statement_line_id)
                .where(
                    BankStatementLineAllocation.org_id == bank_account.org_id,
                    BankStatementLineAllocation.statement_line_id.in_(line_ids),
                )
                .distinct()
            )
        )
    payroll_allocated_by_line: dict[uuid.UUID, int] = {}
    payroll_line_ids = [line.id for line in lines if line.is_payroll and line.amount_minor < 0]
    if payroll_line_ids:
        payroll_allocated_by_line = dict(
            db.execute(
                select(
                    PayrollStatementAllocation.statement_line_id,
                    func.coalesce(func.sum(PayrollStatementAllocation.allocated_minor), 0),
                )
                .where(
                    PayrollStatementAllocation.org_id == bank_account.org_id,
                    PayrollStatementAllocation.statement_line_id.in_(payroll_line_ids),
                )
                .group_by(PayrollStatementAllocation.statement_line_id)
            )
            .tuples()
            .all()
        )
    unmatched = [
        line
        for line in lines
        if (
            (
                line.is_payroll
                and (
                    line.amount_minor >= 0
                    or payroll_allocated_by_line.get(line.id, 0) != abs(line.amount_minor)
                )
            )
            or (
                not line.is_payroll
                and line.id not in allocated_ids
                and line.matched_ledger_entry_id is None
            )
        )
    ]
    if unmatched:
        raise ValueError(
            f"cannot complete reconciliation: {len(unmatched)} statement line(s) remain unmatched"
        )
    calculated = session.opening_balance_minor + sum(line.amount_minor for line in lines)
    if calculated != session.closing_balance_minor:
        raise ValueError(
            f"closing balance mismatch: expected {calculated}, supplied {session.closing_balance_minor}"
        )
    session.status = "completed"
    session.completed_at = datetime.now(UTC)
    session.completed_by = actor_account_id
    db.add(session)
    db.flush()
    return session


def list_reconciliation_sessions(
    db: Session, bank_account: CompanyBankAccount
) -> list[BankReconciliationSession]:
    return list(
        db.scalars(
            select(BankReconciliationSession)
            .where(
                BankReconciliationSession.org_id == bank_account.org_id,
                BankReconciliationSession.bank_account_id == bank_account.id,
            )
            .order_by(BankReconciliationSession.statement_start_date.desc())
        )
    )
