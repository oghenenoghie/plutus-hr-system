import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.bank_reconciliation_session import BankReconciliationSession
from app.models.bank_statement_line import BankStatementLine
from app.models.payroll_reconciliation_exception import PayrollReconciliationException
from app.models.payroll_statement_allocation import PayrollStatementAllocation


def payroll_operations_report(
    db: Session, *, org_id: uuid.UUID, bank_account_id: uuid.UUID
) -> dict[str, object]:
    session_counts = db.execute(
        select(
            func.count(BankReconciliationSession.id),
            func.count(BankReconciliationSession.id).filter(
                BankReconciliationSession.status == "open"
            ),
            func.count(BankReconciliationSession.id).filter(
                BankReconciliationSession.status == "completed"
            ),
        ).where(
            BankReconciliationSession.org_id == org_id,
            BankReconciliationSession.bank_account_id == bank_account_id,
        )
    ).one()

    payroll_lines = db.scalars(
        select(BankStatementLine.id).where(
            BankStatementLine.org_id == org_id,
            BankStatementLine.bank_account_id == bank_account_id,
            BankStatementLine.is_payroll.is_(True),
            BankStatementLine.amount_minor < 0,
        )
    ).all()
    line_count = len(payroll_lines)
    debit_minor = (
        db.scalar(
            select(func.coalesce(func.sum(-BankStatementLine.amount_minor), 0)).where(
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.is_payroll.is_(True),
                BankStatementLine.amount_minor < 0,
            )
        )
        or 0
    )
    allocated_minor = (
        db.scalar(
            select(func.coalesce(func.sum(PayrollStatementAllocation.allocated_minor), 0))
            .join(
                BankStatementLine,
                BankStatementLine.id == PayrollStatementAllocation.statement_line_id,
            )
            .where(
                PayrollStatementAllocation.org_id == org_id,
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.is_payroll.is_(True),
            )
        )
        or 0
    )

    exception_counts = db.execute(
        select(
            func.count(PayrollReconciliationException.id).filter(
                PayrollReconciliationException.status == "open"
            ),
            func.coalesce(
                func.sum(PayrollReconciliationException.amount_minor).filter(
                    PayrollReconciliationException.status == "open"
                ),
                0,
            ),
            func.count(PayrollReconciliationException.id).filter(
                PayrollReconciliationException.status == "resolved"
            ),
            func.coalesce(
                func.sum(PayrollReconciliationException.amount_minor).filter(
                    PayrollReconciliationException.status == "resolved"
                ),
                0,
            ),
        ).where(
            PayrollReconciliationException.org_id == org_id,
            PayrollReconciliationException.bank_account_id == bank_account_id,
        )
    ).one()

    return {
        "bank_account_id": bank_account_id,
        "generated_at": datetime.now(UTC),
        "sessions_total": int(session_counts[0] or 0),
        "sessions_open": int(session_counts[1] or 0),
        "sessions_completed": int(session_counts[2] or 0),
        "payroll_statement_line_count": line_count,
        "payroll_debit_minor": int(debit_minor),
        "allocated_minor": int(allocated_minor),
        "outstanding_minor": max(int(debit_minor) - int(allocated_minor), 0),
        "open_exception_count": int(exception_counts[0] or 0),
        "open_exception_exposure_minor": int(exception_counts[1] or 0),
        "resolved_exception_count": int(exception_counts[2] or 0),
        "resolved_exception_amount_minor": int(exception_counts[3] or 0),
    }
