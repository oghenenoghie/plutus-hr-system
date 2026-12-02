import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.bank_statement_line import BankStatementLine
from app.models.pay_run import PayRun, PayRunStatus
from app.models.payroll_statement_allocation import PayrollStatementAllocation
from app.models.payslip import Payslip


def allocate_payroll_statement_line(
    db: Session,
    *,
    org_id: uuid.UUID,
    statement_line_id: uuid.UUID,
    payslip_id: uuid.UUID,
    allocated_minor: int,
    actor_account_id: uuid.UUID,
) -> PayrollStatementAllocation:
    if allocated_minor <= 0:
        raise ValueError("allocated amount must be greater than zero")

    line = db.scalar(
        select(BankStatementLine)
        .where(BankStatementLine.id == statement_line_id, BankStatementLine.org_id == org_id)
        .with_for_update()
    )
    if line is None:
        raise ValueError("statement line not found")
    if not line.is_payroll:
        raise ValueError("statement line must be classified as payroll before allocation")
    if line.amount_minor >= 0:
        raise ValueError("payroll allocations require an outgoing bank statement line")
    if line.matched_ledger_entry_id is not None:
        raise ValueError("statement line is already matched to a ledger entry")

    payslip = db.scalar(
        select(Payslip).where(Payslip.id == payslip_id, Payslip.org_id == org_id).with_for_update()
    )
    if payslip is None:
        raise ValueError("payslip not found in this organisation")
    pay_run = db.get(PayRun, payslip.pay_run_id)
    if pay_run is None or pay_run.org_id != org_id or pay_run.status != PayRunStatus.LOCKED:
        raise ValueError("payroll reconciliation is available only for locked, unreversed pay runs")
    if payslip.net_minor <= 0:
        raise ValueError("payslip has no positive net amount to settle")

    line_allocated = (
        db.scalar(
            select(func.coalesce(func.sum(PayrollStatementAllocation.allocated_minor), 0)).where(
                PayrollStatementAllocation.org_id == org_id,
                PayrollStatementAllocation.statement_line_id == statement_line_id,
            )
        )
        or 0
    )
    payslip_allocated = (
        db.scalar(
            select(func.coalesce(func.sum(PayrollStatementAllocation.allocated_minor), 0)).where(
                PayrollStatementAllocation.org_id == org_id,
                PayrollStatementAllocation.payslip_id == payslip_id,
            )
        )
        or 0
    )

    if line_allocated + allocated_minor > abs(line.amount_minor):
        raise ValueError("allocation exceeds the unallocated statement amount")
    if payslip_allocated + allocated_minor > payslip.net_minor:
        raise ValueError("allocation exceeds the payslip's outstanding net amount")

    allocation = PayrollStatementAllocation(
        org_id=org_id,
        statement_line_id=statement_line_id,
        payslip_id=payslip_id,
        allocated_minor=allocated_minor,
        created_by=actor_account_id,
    )
    db.add(allocation)
    db.flush()
    return allocation


def payroll_reconciliation_summary(
    db: Session, *, org_id: uuid.UUID, bank_account_id: uuid.UUID
) -> dict[str, object]:
    lines = list(
        db.scalars(
            select(BankStatementLine)
            .where(
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.amount_minor < 0,
                BankStatementLine.is_payroll.is_(True),
            )
            .order_by(BankStatementLine.statement_date.desc(), BankStatementLine.id)
        )
    )
    line_ids = [line.id for line in lines]
    allocations = (
        list(
            db.scalars(
                select(PayrollStatementAllocation)
                .where(
                    PayrollStatementAllocation.org_id == org_id,
                    PayrollStatementAllocation.statement_line_id.in_(line_ids),
                )
                .order_by(PayrollStatementAllocation.created_at)
            )
        )
        if line_ids
        else []
    )
    by_line: dict[uuid.UUID, list[PayrollStatementAllocation]] = {}
    for allocation in allocations:
        by_line.setdefault(allocation.statement_line_id, []).append(allocation)

    output = []
    for line in lines:
        rows = by_line.get(line.id, [])
        allocated = sum(item.allocated_minor for item in rows)
        output.append(
            {
                "statement_line_id": line.id,
                "statement_date": line.statement_date,
                "description": line.description,
                "statement_amount_minor": abs(line.amount_minor),
                "allocated_minor": allocated,
                "unallocated_minor": abs(line.amount_minor) - allocated,
                "allocations": rows,
            }
        )
    allocated_total = sum(item.allocated_minor for item in allocations)
    unallocated_total = sum(abs(line.amount_minor) for line in lines) - allocated_total
    return {
        "bank_account_id": bank_account_id,
        "statement_line_count": len(lines),
        "payroll_statement_line_count": sum(bool(by_line.get(line.id)) for line in lines),
        "allocated_minor": allocated_total,
        "unallocated_minor": unallocated_total,
        "lines": output,
    }


def auto_match_payroll_statement_lines(
    db: Session,
    *,
    org_id: uuid.UUID,
    bank_account_id: uuid.UUID,
    actor_account_id: uuid.UUID,
) -> dict[str, int]:
    """Allocate only unique employee-number matches with an exact outstanding amount.

    This is an explicit operator-triggered action. Batch lines, ambiguous employee
    references, partial amounts and any non-exact match remain for manual review.
    """
    from app.models.employee import Employee

    lines = list(
        db.scalars(
            select(BankStatementLine)
            .where(
                BankStatementLine.org_id == org_id,
                BankStatementLine.bank_account_id == bank_account_id,
                BankStatementLine.is_payroll.is_(True),
                BankStatementLine.amount_minor < 0,
            )
            .order_by(BankStatementLine.statement_date, BankStatementLine.id)
            .with_for_update()
        )
    )
    if not lines:
        return {"matched": 0, "ambiguous": 0, "unmatched": 0}

    existing = list(
        db.scalars(
            select(PayrollStatementAllocation).where(PayrollStatementAllocation.org_id == org_id)
        )
    )
    allocated_by_line: dict[uuid.UUID, int] = {}
    allocated_by_payslip: dict[uuid.UUID, int] = {}
    for allocation in existing:
        allocated_by_line[allocation.statement_line_id] = (
            allocated_by_line.get(allocation.statement_line_id, 0) + allocation.allocated_minor
        )
        allocated_by_payslip[allocation.payslip_id] = (
            allocated_by_payslip.get(allocation.payslip_id, 0) + allocation.allocated_minor
        )

    candidates = list(
        db.execute(
            select(Payslip, Employee)
            .join(Employee, Employee.id == Payslip.employee_id)
            .join(PayRun, PayRun.id == Payslip.pay_run_id)
            .where(Payslip.org_id == org_id, PayRun.status == PayRunStatus.LOCKED)
        ).all()
    )
    matched = 0
    ambiguous = 0
    unmatched = 0
    for line in lines:
        remaining = abs(line.amount_minor) - allocated_by_line.get(line.id, 0)
        if remaining <= 0:
            continue
        description = line.description
        exact_matches = [
            (payslip, employee)
            for payslip, employee in candidates
            if re.search(
                rf"(?<![A-Za-z0-9]){re.escape(employee.employee_number)}(?![A-Za-z0-9])",
                description,
                re.IGNORECASE,
            )
            and payslip.net_minor - allocated_by_payslip.get(payslip.id, 0) == remaining
        ]
        if len(exact_matches) != 1:
            if len(exact_matches) > 1:
                ambiguous += 1
            else:
                unmatched += 1
            continue
        payslip, _employee = exact_matches[0]
        try:
            allocate_payroll_statement_line(
                db,
                org_id=org_id,
                statement_line_id=line.id,
                payslip_id=payslip.id,
                allocated_minor=remaining,
                actor_account_id=actor_account_id,
            )
        except ValueError:
            unmatched += 1
            continue
        allocated_by_line[line.id] = allocated_by_line.get(line.id, 0) + remaining
        allocated_by_payslip[payslip.id] = allocated_by_payslip.get(payslip.id, 0) + remaining
        matched += 1

    return {"matched": matched, "ambiguous": ambiguous, "unmatched": unmatched}
