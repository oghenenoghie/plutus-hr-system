"""Payroll reconciliation exception detection and resolution services."""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.bank_statement_line import BankStatementLine
from app.models.pay_run import PayRun, PayRunStatus
from app.models.payroll_reconciliation_exception import PayrollReconciliationException
from app.models.payroll_statement_allocation import PayrollStatementAllocation
from app.models.payslip import Payslip
from app.services.payroll_reconciliation import payroll_reconciliation_summary


def refresh_payroll_reconciliation_exceptions(
    db: Session, *, org_id: uuid.UUID, bank_account_id: uuid.UUID
) -> list[PayrollReconciliationException]:
    lines = list(
        db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.is_payroll.is_(True),
                BankStatementLine.amount_minor < 0,
            )
        )
    )
    for line in lines:
        allocated = (
            db.scalar(
                select(
                    func.coalesce(func.sum(PayrollStatementAllocation.allocated_minor), 0)
                ).where(
                    PayrollStatementAllocation.org_id == org_id,
                    PayrollStatementAllocation.statement_line_id == line.id,
                )
            )
            or 0
        )
        remaining = abs(line.amount_minor) - allocated
        if remaining > 0:
            _ensure_exception(
                db,
                org_id=org_id,
                bank_account_id=bank_account_id,
                line=line,
                exception_type="unallocated_statement_balance",
                description="Payroll statement transaction has an unallocated balance.",
                amount_minor=remaining,
            )
        elif remaining < 0:
            _ensure_exception(
                db,
                org_id=org_id,
                bank_account_id=bank_account_id,
                line=line,
                exception_type="overallocated_statement_balance",
                description="Payroll statement allocations exceed the bank statement transaction amount.",
                amount_minor=abs(remaining),
            )
        allocations = list(
            db.scalars(
                select(PayrollStatementAllocation).where(
                    PayrollStatementAllocation.org_id == org_id,
                    PayrollStatementAllocation.statement_line_id == line.id,
                )
            )
        )
        for allocation in allocations:
            payslip = db.get(Payslip, allocation.payslip_id)
            pay_run = db.get(PayRun, payslip.pay_run_id) if payslip else None
            if pay_run and pay_run.org_id == org_id and pay_run.status == PayRunStatus.REVERSED:
                _ensure_exception(
                    db,
                    org_id=org_id,
                    bank_account_id=bank_account_id,
                    line=line,
                    exception_type="reversed_pay_run_allocation",
                    description="A payroll statement allocation is linked to a reversed pay run.",
                    amount_minor=allocation.allocated_minor,
                )
    db.flush()
    return list(
        db.scalars(
            select(PayrollReconciliationException)
            .where(
                PayrollReconciliationException.org_id == org_id,
                PayrollReconciliationException.bank_account_id == bank_account_id,
            )
            .order_by(
                PayrollReconciliationException.status,
                PayrollReconciliationException.created_at.desc(),
            )
        )
    )


def _ensure_exception(
    db: Session,
    *,
    org_id: uuid.UUID,
    bank_account_id: uuid.UUID,
    line: BankStatementLine,
    exception_type: str,
    description: str,
    amount_minor: int,
) -> None:
    existing = db.scalar(
        select(PayrollReconciliationException).where(
            PayrollReconciliationException.org_id == org_id,
            PayrollReconciliationException.statement_line_id == line.id,
            PayrollReconciliationException.exception_type == exception_type,
        )
    )
    if existing is None:
        db.add(
            PayrollReconciliationException(
                org_id=org_id,
                bank_account_id=bank_account_id,
                statement_line_id=line.id,
                exception_type=exception_type,
                description=description,
                amount_minor=amount_minor,
                status="open",
            )
        )
    elif existing.status == "open":
        existing.amount_minor = amount_minor
        existing.description = description


def list_payroll_reconciliation_exceptions(
    db: Session, *, org_id: uuid.UUID, bank_account_id: uuid.UUID
) -> list[PayrollReconciliationException]:
    return list(
        db.scalars(
            select(PayrollReconciliationException)
            .where(
                PayrollReconciliationException.org_id == org_id,
                PayrollReconciliationException.bank_account_id == bank_account_id,
            )
            .order_by(
                PayrollReconciliationException.status,
                PayrollReconciliationException.created_at.desc(),
            )
        )
    )


def resolve_payroll_reconciliation_exception(
    db: Session,
    *,
    org_id: uuid.UUID,
    bank_account_id: uuid.UUID,
    exception_id: uuid.UUID,
    actor_account_id: uuid.UUID,
    resolution_note: str,
) -> PayrollReconciliationException:
    exception = db.scalar(
        select(PayrollReconciliationException)
        .where(
            PayrollReconciliationException.id == exception_id,
            PayrollReconciliationException.org_id == org_id,
            PayrollReconciliationException.bank_account_id == bank_account_id,
        )
        .with_for_update()
    )
    if exception is None:
        raise ValueError("payroll reconciliation exception not found")
    if exception.status != "open":
        raise ValueError("only open payroll reconciliation exceptions can be resolved")
    note = resolution_note.strip()
    if len(note) < 5:
        raise ValueError("resolution note must contain at least 5 characters")
    exception.status = "resolved"
    exception.resolution_note = note
    exception.resolved_by = actor_account_id
    exception.resolved_at = datetime.now(UTC)
    db.flush()
    return exception


def summarize_payroll_reconciliation_exceptions(
    db: Session,
    *,
    org_id: uuid.UUID,
    bank_account_id: uuid.UUID,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, object]:
    exceptions_query = (
        select(PayrollReconciliationException)
        .join(
            BankStatementLine,
            BankStatementLine.id == PayrollReconciliationException.statement_line_id,
        )
        .where(
            PayrollReconciliationException.org_id == org_id,
            PayrollReconciliationException.bank_account_id == bank_account_id,
        )
    )
    if start_date is not None:
        exceptions_query = exceptions_query.where(BankStatementLine.statement_date >= start_date)
    if end_date is not None:
        exceptions_query = exceptions_query.where(BankStatementLine.statement_date <= end_date)
    exceptions = list(
        db.scalars(
            exceptions_query.order_by(
                PayrollReconciliationException.status,
                PayrollReconciliationException.created_at.desc(),
            )
        )
    )
    open_items = [item for item in exceptions if item.status == "open"]
    resolved_items = [item for item in exceptions if item.status == "resolved"]
    type_counts: dict[str, int] = {}
    for item in exceptions:
        type_counts[item.exception_type] = type_counts.get(item.exception_type, 0) + 1
    reconciliation = payroll_reconciliation_summary(
        db, org_id=org_id, bank_account_id=bank_account_id
    )
    reconciliation_lines = [
        line
        for line in reconciliation["lines"]
        if (start_date is None or line["statement_date"] >= start_date)
        and (end_date is None or line["statement_date"] <= end_date)
    ]
    statement_lines = list(
        db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.is_payroll.is_(True),
                BankStatementLine.amount_minor < 0,
            )
        )
    )
    statement_lines = [
        line
        for line in statement_lines
        if (start_date is None or line.statement_date >= start_date)
        and (end_date is None or line.statement_date <= end_date)
    ]
    partial_count = sum(
        1
        for line in reconciliation_lines
        if line["allocated_minor"] > 0 and line["unallocated_minor"] > 0
    )
    allocation_count = sum(len(line["allocations"]) for line in reconciliation_lines)
    return {
        "total_count": len(exceptions),
        "open_count": len(open_items),
        "resolved_count": len(resolved_items),
        "open_exposure_minor": sum(item.amount_minor for item in open_items),
        "resolved_amount_minor": sum(item.amount_minor for item in resolved_items),
        "exception_type_counts": type_counts,
        "payroll_statement_line_count": len(reconciliation_lines),
        "unmatched_statement_line_count": sum(
            1 for line in statement_lines if line.matched_ledger_entry_id is None
        ),
        "allocation_count": allocation_count,
        "allocated_minor": sum(line["allocated_minor"] for line in reconciliation_lines),
        "unallocated_minor": sum(line["unallocated_minor"] for line in reconciliation_lines),
        "partial_settlement_count": partial_count,
        "overallocated_exception_count": type_counts.get("overallocated_statement_balance", 0),
    }
