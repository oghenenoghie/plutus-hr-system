import uuid
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.payslip_disbursement_record import DisbursementStatus, PayslipDisbursementRecord


def record_disbursement_outcome(
    db: Session,
    *,
    org_id: uuid.UUID,
    payslip_id: uuid.UUID,
    status: DisbursementStatus,
    recorded_by: uuid.UUID,
    reference: str | None = None,
    note: str | None = None,
) -> PayslipDisbursementRecord:
    """Records a confirmed outcome for one payslip's disbursement — a new
    row always, never an edit (see the model docstring), so a settled
    retry after an earlier failure keeps the failed attempt visible too."""
    record = PayslipDisbursementRecord(
        org_id=org_id,
        payslip_id=payslip_id,
        status=status,
        reference=reference,
        note=note,
        recorded_by=recorded_by,
    )
    db.add(record)
    db.flush()
    return record


def list_disbursement_outcomes(
    db: Session, *, payslip_id: uuid.UUID
) -> list[PayslipDisbursementRecord]:
    return list(
        db.scalars(
            select(PayslipDisbursementRecord)
            .where(PayslipDisbursementRecord.payslip_id == payslip_id)
            .order_by(PayslipDisbursementRecord.created_at.desc())
        )
    )


def latest_disbursement_status(
    db: Session, *, payslip_id: uuid.UUID
) -> PayslipDisbursementRecord | None:
    return db.scalar(
        select(PayslipDisbursementRecord)
        .where(PayslipDisbursementRecord.payslip_id == payslip_id)
        .order_by(PayslipDisbursementRecord.created_at.desc())
        .limit(1)
    )


def list_pay_run_disbursement_status(
    db: Session, *, pay_run_id: uuid.UUID
) -> list[dict[str, object]]:
    """Return one current payment-status row per payslip in a locked run.

    Outcome rows are append-only; the newest row is the current status while
    attempt_count preserves visibility of failed attempts and subsequent retries.
    """
    from app.models.employee import Employee
    from app.models.payslip import Payslip

    payslips = db.execute(
        select(Payslip, Employee)
        .join(Employee, Employee.id == Payslip.employee_id)
        .where(Payslip.pay_run_id == pay_run_id)
        .order_by(Employee.employee_number)
    ).all()
    payslip_ids = [payslip.id for payslip, _employee in payslips]
    outcomes = (
        list(
            db.scalars(
                select(PayslipDisbursementRecord)
                .where(PayslipDisbursementRecord.payslip_id.in_(payslip_ids))
                .order_by(PayslipDisbursementRecord.created_at.desc())
            )
        )
        if payslip_ids
        else []
    )
    by_payslip: dict[uuid.UUID, list[PayslipDisbursementRecord]] = {}
    for outcome in outcomes:
        by_payslip.setdefault(outcome.payslip_id, []).append(outcome)

    result: list[dict[str, object]] = []
    for payslip, employee in payslips:
        attempts = by_payslip.get(payslip.id, [])
        latest = attempts[0] if attempts else None
        result.append(
            {
                "payslip_id": payslip.id,
                "employee_id": employee.id,
                "employee_number": employee.employee_number,
                "employee_name": employee.full_name,
                "net_minor": payslip.net_minor,
                "status": latest.status if latest else None,
                "attempt_count": len(attempts),
                "latest_reference": latest.reference if latest else None,
                "latest_note": latest.note if latest else None,
                "last_recorded_at": latest.created_at if latest else None,
            }
        )
    return result


def pay_run_disbursement_reconciliation(
    db: Session, *, pay_run_id: uuid.UUID
) -> dict[str, object]:
    """Build a read-only settlement summary and exception list for a locked pay run."""
    rows = list_pay_run_disbursement_status(db, pay_run_id=pay_run_id)
    settled_rows = [row for row in rows if row["status"] == DisbursementStatus.SETTLED]
    failed_rows = [row for row in rows if row["status"] == DisbursementStatus.FAILED]
    pending_rows = [row for row in rows if row["status"] is None]

    expected_total = sum(cast(int, row["net_minor"]) for row in rows)
    settled_total = sum(cast(int, row["net_minor"]) for row in settled_rows)
    failed_total = sum(cast(int, row["net_minor"]) for row in failed_rows)
    pending_total = sum(cast(int, row["net_minor"]) for row in pending_rows)

    if not failed_rows and not pending_rows:
        reconciliation_status = "settled"
    elif failed_rows:
        reconciliation_status = "exceptions"
    else:
        reconciliation_status = "pending"

    return {
        "pay_run_id": pay_run_id,
        "employee_count": len(rows),
        "expected_total_minor": expected_total,
        "settled_total_minor": settled_total,
        "failed_total_minor": failed_total,
        "pending_total_minor": pending_total,
        "outstanding_total_minor": failed_total + pending_total,
        "settled_count": len(settled_rows),
        "failed_count": len(failed_rows),
        "pending_count": len(pending_rows),
        "reconciliation_status": reconciliation_status,
        "exceptions": [row for row in rows if row["status"] != DisbursementStatus.SETTLED],
    }
