"""The old ledger-account bank reconciliation, kept read-only.

Bank statements used to be reconciled two ways: against a chart-of-accounts
code (this module, `ledger_statement_lines`) and against a company bank
account (`company_bank_accounts`, `bank_statement_lines`, reconciliation
sessions, split allocations, statement import, payroll reconciliation). The
audit (Phase 8, A16) keeps the bank-account one and freezes this one.

So nothing here writes any more. The rows already recorded stay visible as
history, and the summary shows which accounts still have unmatched lines,
so an accountant can enter those transactions in the bank-account
reconciliation. Nothing is moved or deleted automatically.
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.ledger import LedgerEntry
from app.models.ledger_statement_line import LedgerStatementLine

FROZEN_MESSAGE = (
    "Ledger-account bank reconciliation is closed to new work. Its existing lines "
    "stay visible as history. Reconcile bank statements by company bank account "
    "instead: Bank Reconciliation > By Bank Account in the app, or "
    "/api/v1/company-bank-accounts/{bank_account_id}/reconciliation in the API."
)


@dataclass(frozen=True)
class LedgerReconciliationStatus:
    unmatched_statement_lines: list[LedgerStatementLine]
    unmatched_ledger_entries: list[LedgerEntry]


@dataclass(frozen=True)
class LedgerReconciliationAccountHistory:
    account_code: str
    line_count: int
    matched_count: int
    unmatched_count: int
    unmatched_amount_minor: int
    first_transaction_date: date
    last_transaction_date: date


def reconciliation_status(
    db: Session, org_id: uuid.UUID, account_code: str
) -> LedgerReconciliationStatus:
    unmatched_statement_lines = list(
        db.scalars(
            select(LedgerStatementLine)
            .where(
                LedgerStatementLine.org_id == org_id,
                LedgerStatementLine.account_code == account_code,
                LedgerStatementLine.matched_ledger_entry_id.is_(None),
            )
            .order_by(LedgerStatementLine.transaction_date)
        )
    )
    matched_ledger_entry_ids = select(LedgerStatementLine.matched_ledger_entry_id).where(
        LedgerStatementLine.matched_ledger_entry_id.is_not(None)
    )
    unmatched_ledger_entries = list(
        db.scalars(
            select(LedgerEntry)
            .where(
                LedgerEntry.org_id == org_id,
                LedgerEntry.account == account_code,
                LedgerEntry.id.not_in(matched_ledger_entry_ids),
            )
            .order_by(LedgerEntry.created_at)
        )
    )
    return LedgerReconciliationStatus(
        unmatched_statement_lines=unmatched_statement_lines,
        unmatched_ledger_entries=unmatched_ledger_entries,
    )


def list_statement_lines(
    db: Session,
    org_id: uuid.UUID,
    *,
    account_code: str | None = None,
    unmatched_only: bool = False,
) -> list[LedgerStatementLine]:
    """Every recorded line, matched or not, oldest first within each account."""
    query = select(LedgerStatementLine).where(LedgerStatementLine.org_id == org_id)
    if account_code is not None:
        query = query.where(LedgerStatementLine.account_code == account_code)
    if unmatched_only:
        query = query.where(LedgerStatementLine.matched_ledger_entry_id.is_(None))
    return list(
        db.scalars(
            query.order_by(
                LedgerStatementLine.account_code,
                LedgerStatementLine.transaction_date,
                LedgerStatementLine.created_at,
            )
        )
    )


def history_summary(db: Session, org_id: uuid.UUID) -> list[LedgerReconciliationAccountHistory]:
    """One row per account code that has recorded lines. unmatched_amount_minor
    is the signed total of the unmatched lines (deposits positive)."""
    unmatched = LedgerStatementLine.matched_ledger_entry_id.is_(None)
    rows = db.execute(
        select(
            LedgerStatementLine.account_code,
            func.count(LedgerStatementLine.id),
            func.count(LedgerStatementLine.matched_ledger_entry_id),
            func.coalesce(
                func.sum(case((unmatched, LedgerStatementLine.amount_minor), else_=0)), 0
            ),
            func.min(LedgerStatementLine.transaction_date),
            func.max(LedgerStatementLine.transaction_date),
        )
        .where(LedgerStatementLine.org_id == org_id)
        .group_by(LedgerStatementLine.account_code)
        .order_by(LedgerStatementLine.account_code)
    ).all()
    return [
        LedgerReconciliationAccountHistory(
            account_code=account_code,
            line_count=int(line_count),
            matched_count=int(matched_count),
            unmatched_count=int(line_count) - int(matched_count),
            unmatched_amount_minor=int(unmatched_amount),
            first_transaction_date=first_date,
            last_transaction_date=last_date,
        )
        for account_code, line_count, matched_count, unmatched_amount, first_date, last_date in rows
    ]
