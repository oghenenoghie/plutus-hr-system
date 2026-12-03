import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.bank_reconciliation_adjustment import (
    BankReconciliationAdjustment,
    BankReconciliationAdjustmentReversal,
)
from app.models.bank_reconciliation_session import BankReconciliationSession
from app.models.bank_statement_line import BankStatementLine
from app.models.company_bank_account import CompanyBankAccount
from app.models.journal_entry import JournalSourceType
from app.models.ledger import LedgerEntry
from app.services.bank_reconciliation import match_line
from app.services.bank_reconciliation_sessions import (
    _lock_bank_account,
    ensure_statement_date_editable,
)
from app.services.posting import post_journal, reverse_journal


def create_reconciliation_adjustment(
    db: Session,
    bank_account: CompanyBankAccount,
    *,
    session_id: uuid.UUID,
    statement_date: date,
    amount_minor: int,
    offset_account_code: str,
    reason: str,
    actor_account_id: uuid.UUID,
) -> BankReconciliationAdjustment:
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
    if session.status != "open":
        raise ValueError("adjustments can only be posted to an open reconciliation session")
    if not session.statement_start_date <= statement_date <= session.statement_end_date:
        raise ValueError("adjustment date must fall within the statement period")
    if amount_minor == 0:
        raise ValueError("adjustment amount cannot be zero")
    if not reason.strip():
        raise ValueError("an adjustment reason is required")
    if not offset_account_code.strip() or offset_account_code == bank_account.chart_account_code:
        raise ValueError("select a valid offset account different from the bank account")
    ensure_statement_date_editable(db, bank_account, statement_date)

    adjustment_id = uuid.uuid4()
    absolute_amount = abs(amount_minor)
    if amount_minor > 0:
        lines = [
            PostingLine(bank_account.chart_account_code, debit_minor=absolute_amount),
            PostingLine(offset_account_code, credit_minor=absolute_amount),
        ]
    else:
        lines = [
            PostingLine(offset_account_code, debit_minor=absolute_amount),
            PostingLine(bank_account.chart_account_code, credit_minor=absolute_amount),
        ]
    journal = post_journal(
        db,
        org_id=bank_account.org_id,
        entry_date=statement_date,
        source_type=JournalSourceType.BANK_TRANSACTION,
        source_id=adjustment_id,
        source_event="bank_reconciliation.adjustment",
        description=f"Bank reconciliation adjustment: {reason.strip()}",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    ledger_entry_id = db.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.org_id == bank_account.org_id,
            LedgerEntry.journal_entry_id == journal.id,
            LedgerEntry.account == bank_account.chart_account_code,
        )
    )
    if ledger_entry_id is None:
        raise ValueError("the adjustment journal did not create a bank ledger line")
    statement_line = BankStatementLine(
        org_id=bank_account.org_id,
        bank_account_id=bank_account.id,
        statement_date=statement_date,
        description=f"Adjustment: {reason.strip()}"[:500],
        amount_minor=amount_minor,
    )
    db.add(statement_line)
    db.flush()
    match_line(db, statement_line, bank_account, ledger_entry_id=ledger_entry_id)
    adjustment = BankReconciliationAdjustment(
        id=adjustment_id,
        org_id=bank_account.org_id,
        session_id=session.id,
        bank_account_id=bank_account.id,
        journal_entry_id=journal.id,
        statement_date=statement_date,
        amount_minor=amount_minor,
        offset_account_code=offset_account_code,
        reason=reason.strip()[:500],
        created_by=actor_account_id,
    )
    db.add(adjustment)
    db.flush()
    return adjustment


def reverse_reconciliation_adjustment(
    db: Session,
    bank_account: CompanyBankAccount,
    *,
    session_id: uuid.UUID,
    adjustment_id: uuid.UUID,
    reversal_date: date,
    reason: str,
    actor_account_id: uuid.UUID,
) -> BankReconciliationAdjustmentReversal:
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
    if session.status != "open":
        raise ValueError(
            "adjustments can only be reversed while the reconciliation session is open"
        )
    if not session.statement_start_date <= reversal_date <= session.statement_end_date:
        raise ValueError("reversal date must fall within the statement period")
    if not reason.strip():
        raise ValueError("a reversal reason is required")
    adjustment = db.scalar(
        select(BankReconciliationAdjustment).where(
            BankReconciliationAdjustment.id == adjustment_id,
            BankReconciliationAdjustment.org_id == bank_account.org_id,
            BankReconciliationAdjustment.session_id == session.id,
            BankReconciliationAdjustment.bank_account_id == bank_account.id,
        )
    )
    if adjustment is None:
        raise ValueError("reconciliation adjustment not found")
    existing = db.scalar(
        select(BankReconciliationAdjustmentReversal.id).where(
            BankReconciliationAdjustmentReversal.org_id == bank_account.org_id,
            BankReconciliationAdjustmentReversal.adjustment_id == adjustment.id,
        )
    )
    if existing is not None:
        raise ValueError("this adjustment has already been reversed")
    ensure_statement_date_editable(db, bank_account, reversal_date)
    journal = reverse_journal(
        db,
        org_id=bank_account.org_id,
        journal_id=adjustment.journal_entry_id,
        reversal_date=reversal_date,
        reason=reason.strip(),
        actor_account_id=actor_account_id,
        line_description=f"Bank reconciliation adjustment reversal: {reason.strip()}",
    )
    ledger_entry_id = db.scalar(
        select(LedgerEntry.id).where(
            LedgerEntry.org_id == bank_account.org_id,
            LedgerEntry.journal_entry_id == journal.id,
            LedgerEntry.account == bank_account.chart_account_code,
        )
    )
    if ledger_entry_id is None:
        raise ValueError("the reversal journal did not create a bank ledger line")
    statement_line = BankStatementLine(
        org_id=bank_account.org_id,
        bank_account_id=bank_account.id,
        statement_date=reversal_date,
        description=f"Adjustment reversal: {reason.strip()}"[:500],
        amount_minor=-adjustment.amount_minor,
    )
    db.add(statement_line)
    db.flush()
    match_line(db, statement_line, bank_account, ledger_entry_id=ledger_entry_id)
    reversal = BankReconciliationAdjustmentReversal(
        org_id=bank_account.org_id,
        adjustment_id=adjustment.id,
        reversal_journal_entry_id=journal.id,
        reversal_reason=reason.strip()[:500],
        created_by=actor_account_id,
    )
    db.add(reversal)
    db.flush()
    return reversal


def list_reconciliation_adjustments(
    db: Session, bank_account: CompanyBankAccount, session_id: uuid.UUID
) -> list[tuple[BankReconciliationAdjustment, bool]]:
    return list(
        db.execute(
            select(
                BankReconciliationAdjustment,
                BankReconciliationAdjustmentReversal.id.is_not(None),
            )
            .outerjoin(
                BankReconciliationAdjustmentReversal,
                BankReconciliationAdjustmentReversal.adjustment_id
                == BankReconciliationAdjustment.id,
            )
            .where(
                BankReconciliationAdjustment.org_id == bank_account.org_id,
                BankReconciliationAdjustment.bank_account_id == bank_account.id,
                BankReconciliationAdjustment.session_id == session_id,
            )
            .order_by(BankReconciliationAdjustment.created_at)
        )
        .tuples()
        .all()
    )
