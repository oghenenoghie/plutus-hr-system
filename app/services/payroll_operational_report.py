"""Read-only payroll reconciliation operations reporting."""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.bank_reconciliation_session import BankReconciliationSession
from app.models.bank_statement_line import BankStatementLine
from app.models.payroll_reconciliation_exception import PayrollReconciliationException
from app.models.payroll_statement_allocation import PayrollStatementAllocation


def build_payroll_operational_report(
    db: Session,
    *,
    org_id: uuid.UUID,
    bank_account_id: uuid.UUID,
    start_date: date,
    end_date: date,
) -> dict[str, object]:
    """Build a date-scoped, tenant-safe report from statement dates."""
    lines = list(
        db.scalars(
            select(BankStatementLine)
            .where(
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.is_payroll.is_(True),
                BankStatementLine.amount_minor < 0,
                BankStatementLine.statement_date >= start_date,
                BankStatementLine.statement_date <= end_date,
            )
            .order_by(BankStatementLine.statement_date, BankStatementLine.id)
        )
    )
    line_ids = [line.id for line in lines]
    allocations = (
        list(
            db.scalars(
                select(PayrollStatementAllocation).where(
                    PayrollStatementAllocation.org_id == org_id,
                    PayrollStatementAllocation.statement_line_id.in_(line_ids),
                )
            )
        )
        if line_ids
        else []
    )
    allocated_by_line: dict[uuid.UUID, int] = {}
    for allocation in allocations:
        allocated_by_line[allocation.statement_line_id] = (
            allocated_by_line.get(allocation.statement_line_id, 0) + allocation.allocated_minor
        )

    line_exceptions = (
        list(
            db.scalars(
                select(PayrollReconciliationException).where(
                    PayrollReconciliationException.org_id == org_id,
                    PayrollReconciliationException.bank_account_id == bank_account_id,
                    PayrollReconciliationException.statement_line_id.in_(line_ids),
                    PayrollReconciliationException.status.in_(("open", "resolved")),
                )
            )
        )
        if line_ids
        else []
    )
    exceptions = [item for item in line_exceptions if item.status == "open"]
    resolved_exceptions = [item for item in line_exceptions if item.status == "resolved"]
    exceptions_by_line: dict[uuid.UUID, int] = {}
    for exception in exceptions:
        exceptions_by_line[exception.statement_line_id] = (
            exceptions_by_line.get(exception.statement_line_id, 0) + 1
        )

    output_lines = []
    fully_settled = partially_settled = unmatched = 0
    statement_total = allocated_total = unallocated_total = 0
    for line in lines:
        statement_amount = abs(line.amount_minor)
        allocated = allocated_by_line.get(line.id, 0)
        unallocated = max(statement_amount - allocated, 0)
        if allocated >= statement_amount:
            settlement_status = "fully_settled"
            fully_settled += 1
        elif allocated > 0:
            settlement_status = "partially_settled"
            partially_settled += 1
        else:
            settlement_status = "unmatched"
            unmatched += 1
        statement_total += statement_amount
        allocated_total += allocated
        unallocated_total += unallocated
        output_lines.append(
            {
                "statement_line_id": line.id,
                "statement_date": line.statement_date,
                "description": line.description,
                "statement_amount_minor": statement_amount,
                "allocated_minor": allocated,
                "unallocated_minor": unallocated,
                "settlement_status": settlement_status,
                "open_exception_count": exceptions_by_line.get(line.id, 0),
            }
        )

    sessions = list(
        db.scalars(
            select(BankReconciliationSession)
            .where(
                BankReconciliationSession.org_id == org_id,
                BankReconciliationSession.bank_account_id == bank_account_id,
                BankReconciliationSession.statement_start_date <= end_date,
                BankReconciliationSession.statement_end_date >= start_date,
            )
            .order_by(BankReconciliationSession.statement_start_date.desc())
        )
    )
    open_sessions = sum(1 for item in sessions if item.status == "open")
    completed_sessions = sum(1 for item in sessions if item.status == "completed")
    return {
        "bank_account_id": bank_account_id,
        "generated_at": datetime.now(UTC),
        "start_date": start_date,
        "end_date": end_date,
        "statement_line_count": len(lines),
        "fully_settled_line_count": fully_settled,
        "partially_settled_line_count": partially_settled,
        "unmatched_line_count": unmatched,
        "statement_amount_minor": statement_total,
        "allocated_minor": allocated_total,
        "unallocated_minor": unallocated_total,
        "open_exception_count": len(exceptions),
        "open_exception_amount_minor": sum(item.amount_minor for item in exceptions),
        "resolved_exception_count": len(resolved_exceptions),
        "resolved_exception_amount_minor": sum(item.amount_minor for item in resolved_exceptions),
        "open_session_count": open_sessions,
        "completed_session_count": completed_sessions,
        "lines": output_lines,
        "sessions": [
            {
                "id": item.id,
                "statement_start_date": item.statement_start_date,
                "statement_end_date": item.statement_end_date,
                "status": item.status,
                "opening_balance_minor": item.opening_balance_minor,
                "closing_balance_minor": item.closing_balance_minor,
                "completed_at": item.completed_at,
            }
            for item in sessions
        ],
    }
