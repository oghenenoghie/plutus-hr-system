import re
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.bank_statement_line import BankStatementLine
from app.models.employee import Employee
from app.models.pay_run import PayRun, PayRunStatus
from app.models.payroll_statement_allocation import PayrollStatementAllocation
from app.models.payslip import Payslip


def payroll_match_suggestions(
    db: Session, *, org_id: uuid.UUID, statement_line: BankStatementLine, limit: int = 10
) -> list[dict[str, Any]]:
    """Return explainable, read-only candidates; never creates an allocation."""
    if statement_line.org_id != org_id or not statement_line.is_payroll:
        raise ValueError("statement line must be classified as payroll in this organisation")
    if statement_line.amount_minor >= 0 or statement_line.matched_ledger_entry_id is not None:
        raise ValueError("suggestions require an unmatched outgoing payroll statement line")

    allocated_to_line = (
        db.scalar(
            select(func.coalesce(func.sum(PayrollStatementAllocation.allocated_minor), 0)).where(
                PayrollStatementAllocation.org_id == org_id,
                PayrollStatementAllocation.statement_line_id == statement_line.id,
            )
        )
        or 0
    )
    remaining_line_minor = abs(statement_line.amount_minor) - allocated_to_line
    if remaining_line_minor <= 0:
        return []

    allocations = db.execute(
        select(
            PayrollStatementAllocation.payslip_id,
            func.sum(PayrollStatementAllocation.allocated_minor),
        )
        .where(PayrollStatementAllocation.org_id == org_id)
        .group_by(PayrollStatementAllocation.payslip_id)
    ).all()
    allocated_by_payslip = {payslip_id: int(total) for payslip_id, total in allocations}

    rows = db.execute(
        select(Payslip, Employee, PayRun)
        .join(Employee, Employee.id == Payslip.employee_id)
        .join(PayRun, PayRun.id == Payslip.pay_run_id)
        .where(
            Payslip.org_id == org_id,
            Employee.org_id == org_id,
            PayRun.org_id == org_id,
            PayRun.status == PayRunStatus.LOCKED,
            Payslip.net_minor > 0,
        )
        .order_by(PayRun.period_end.desc(), Employee.full_name)
    ).all()

    description = re.sub(r"[^a-z0-9]+", " ", statement_line.description.casefold()).strip()
    candidates: list[dict[str, Any]] = []
    for payslip, employee, pay_run in rows:
        outstanding = payslip.net_minor - allocated_by_payslip.get(payslip.id, 0)
        if outstanding <= 0:
            continue
        number = re.sub(r"[^a-z0-9]+", " ", (employee.employee_number or "").casefold()).strip()
        name = re.sub(r"[^a-z0-9]+", " ", employee.full_name.casefold()).strip()
        number_match = bool(number and f" {number} " in f" {description} ")
        name_match = bool(name and len(name) >= 5 and f" {name} " in f" {description} ")
        if not number_match and not name_match:
            continue
        exact_amount = outstanding == remaining_line_minor
        evidence = (
            ["employee number in bank description"]
            if number_match
            else ["employee full name in bank description"]
        )
        if exact_amount:
            evidence.append("exact outstanding amount match")
        candidates.append(
            {
                "payslip_id": payslip.id,
                "pay_run_id": pay_run.id,
                "employee_name": employee.full_name,
                "employee_number": employee.employee_number,
                "period_start": pay_run.period_start,
                "period_end": pay_run.period_end,
                "net_minor": payslip.net_minor,
                "outstanding_minor": outstanding,
                "statement_remaining_minor": remaining_line_minor,
                "exact_amount_match": exact_amount,
                "confidence_score": (100 if number_match else 90) + (10 if exact_amount else 0),
                "evidence": evidence,
            }
        )
    candidates.sort(key=lambda item: (-item["confidence_score"], item["employee_name"]))
    return candidates[: max(1, min(limit, 25))]
