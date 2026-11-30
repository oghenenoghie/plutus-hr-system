import uuid
from datetime import UTC, date, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.domain.payroll.tin import MissingTinError, ensure_tin_present
from app.models.employee import Employee, LifecycleState
from app.models.journal_entry import JournalSourceType
from app.models.leave_encashment import LeaveEncashmentRequest, LeaveEncashmentStatus
from app.models.ledger import LedgerEntry
from app.models.loan import Loan, LoanRepayment, LoanStatus
from app.models.overtime import Overtime, OvertimeStatus
from app.models.pay_run import PayRun, PayRunStatus
from app.models.pay_run_variance_flag import PayRunVarianceFlag, VarianceFlagType
from app.models.payslip import Payslip
from app.models.statutory_liability import LiabilityStatus, StatutoryLiability
from app.schemas.payroll import PayslipOut
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.engine_payroll import require_rules_for_run, simulate_engine_payslip
from app.services.jurisdiction import organisation_country, require_approved_rules, uses_engine
from app.services.payroll import (
    outstanding_loan_balance,
    process_employee_payslip,
    run_pay_run,
)
from app.services.posting import post_journal, reverse_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code
from app.services.simulation import SimulationInput, simulate_payslip
    outstanding_loan_balance,
    process_employee_payslip,
    run_pay_run,
)
from app.domain.accounting.posting_rules import PostingLine
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.posting import post_journal, reverse_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code
from app.services.simulation import SimulationInput, simulate_payslip
from app.services.statutory_liability import liability_label

# A gross swing at or above this fraction of the previous locked run's
# figure for the same employee gets flagged for a human to look at before
# the run can be validated — not blocked outright, since a real raise or
# bonus should trigger exactly this and still be approvable via override.
_GROSS_SWING_THRESHOLD = 0.30


class PayRunLifecycleError(Exception):
    """A pay-run state transition was attempted out of order, or validate
    found something that needs a human's attention (a missing TIN,
    unacknowledged variance flags) — the API layer translates this to a
    409."""


def _previous_locked_run(db: Session, pay_run: PayRun) -> PayRun | None:
    return db.scalar(
        select(PayRun)
        .where(
            PayRun.org_id == pay_run.org_id,
            PayRun.frequency == pay_run.frequency,
            PayRun.status == PayRunStatus.LOCKED,
            PayRun.period_end < pay_run.period_end,
        )
        .order_by(PayRun.period_end.desc())
        .limit(1)
    )


def _simulated_gross(db: Session, *, employee: Employee, period_end: date) -> int:
    """The employee's gross this period at their stored pay, worked out by
    their country's own payroll path. A calculation that can't run (missing
    employee data, say) refuses here as it would at lock."""
    country = organisation_country(db, employee.org_id)
    if uses_engine(country):
        return simulate_engine_payslip(
            db, employee=employee, country=country, period_end=period_end
        ).gross_minor
    return simulate_payslip(
        db, employee=employee, scenario=SimulationInput(period_end=period_end)
    ).gross_minor


def _detect_variance(
    db: Session, *, pay_run: PayRun, employees: list[Employee]
) -> list[PayRunVarianceFlag]:
    """Compares this (not-yet-persisted) run against the org's last locked
    run of the same frequency: an employee whose gross would swing 30%+, or
    an employee who was active and paid last time but is missing from this
    run's employee set. No previous locked run of this frequency means
    nothing to compare against — no flags are possible yet.
    """
    previous_run = _previous_locked_run(db, pay_run)
    if previous_run is None:
        return []

    previous_gross_by_employee = {
        employee_id: gross_minor
        for employee_id, gross_minor in db.execute(
            select(Payslip.employee_id, Payslip.gross_minor).where(
                Payslip.pay_run_id == previous_run.id
            )
        ).all()
    }

    current_employee_ids = {employee.id for employee in employees}
    flags: list[PayRunVarianceFlag] = []

    for employee in employees:
        previous_gross = previous_gross_by_employee.get(employee.id)
        if previous_gross is None or previous_gross == 0:
            continue
        new_gross = _simulated_gross(db, employee=employee, period_end=pay_run.period_end)
        pct_change = (new_gross - previous_gross) / previous_gross
        if abs(pct_change) >= _GROSS_SWING_THRESHOLD:
            flags.append(
                PayRunVarianceFlag(
                    org_id=pay_run.org_id,
                    pay_run_id=pay_run.id,
                    employee_id=employee.id,
                    flag_type=VarianceFlagType.GROSS_SWING,
                    detail={
                        "previous_gross_minor": previous_gross,
                        "new_gross_minor": new_gross,
                        "pct_change": round(pct_change, 4),
                    },
                )
            )

    missing_employee_ids = set(previous_gross_by_employee) - current_employee_ids
    if missing_employee_ids:
        still_active = db.scalars(
            select(Employee).where(
                Employee.id.in_(missing_employee_ids),
                Employee.lifecycle_state == LifecycleState.ACTIVE,
            )
        )
        for employee in still_active:
            flags.append(
                PayRunVarianceFlag(
                    org_id=pay_run.org_id,
                    pay_run_id=pay_run.id,
                    employee_id=employee.id,
                    flag_type=VarianceFlagType.EMPLOYEE_MISSING,
                    detail={
                        "employee_number": employee.employee_number,
                        "previous_pay_run_id": str(previous_run.id),
                    },
                )
            )

    return flags


def validate_pay_run(db: Session, *, pay_run: PayRun, override_variance: bool = False) -> PayRun:
    """draft -> validated. Re-checks TIN against current employee records
    (an employee's TIN can change between draft and validate) and runs
    variance detection. Nothing is persisted as a Payslip/LedgerEntry here
    — only lock_pay_run (via run_pay_run) writes those, so a validate
    re-attempt is always safe to repeat.
    """
    if pay_run.status != PayRunStatus.DRAFT:
        raise PayRunLifecycleError(f"pay run is {pay_run.status.value}, not draft")
    # Locking is where payslips are calculated; a country without approved
    # rules is refused here rather than only at that last step, and so is an
    # engine country with no approved rule set for this period and frequency.
    country = require_approved_rules(db, pay_run.org_id, tax_type="payroll")
    if uses_engine(country):
        require_rules_for_run(
            db,
            org_id=pay_run.org_id,
            country_code=country,
            period_end=pay_run.period_end,
            frequency=pay_run.frequency,
        )

    employees = list(
        db.scalars(
            select(Employee)
            .where(Employee.id.in_(pay_run.employee_ids))
            .order_by(Employee.employee_number)
        )
    )
    without_tin = []
    for employee in employees:
        try:
            ensure_tin_present(employee.tin)
        except MissingTinError:
            without_tin.append(employee.employee_number)
    if without_tin:
        who = (
            f"employee {without_tin[0]} has"
            if len(without_tin) == 1
            else f"employees {', '.join(without_tin)} have"
        )
        raise PayRunLifecycleError(
            f"{who} no valid TIN: add it on the employee's page, then validate again"
        )

    db.execute(delete(PayRunVarianceFlag).where(PayRunVarianceFlag.pay_run_id == pay_run.id))
    flags = _detect_variance(db, pay_run=pay_run, employees=employees)
    now = datetime.now(UTC)
    if override_variance:
        for flag in flags:
            flag.acknowledged = True
            flag.acknowledged_at = now
    for flag in flags:
        db.add(flag)
    db.flush()

    unacknowledged = [flag for flag in flags if not flag.acknowledged]
    if unacknowledged:
        # Committed here rather than left to the caller's session lifecycle:
        # the API layer turns this into a 409, and an exception propagating
        # out of a request's tenant_session rolls the whole transaction
        # back (see tenant_session's except clause) — without this commit,
        # the flags a caller needs to review via GET .../variance-flags
        # before retrying with override_variance would vanish with it.
        db.commit()
        raise PayRunLifecycleError(
            f"{len(unacknowledged)} unacknowledged variance flag(s) — "
            "review GET /pay-runs/{id}/variance-flags, then retry with override_variance"
        )

    pay_run.status = PayRunStatus.VALIDATED
    pay_run.validated_at = now
    db.add(pay_run)
    return pay_run


def preview_pay_run(db: Session, *, org_id: uuid.UUID, pay_run: PayRun) -> list[PayslipOut]:
    """The payslips a draft or validated run would produce if it were
    locked now: each employee is computed exactly as lock_pay_run would
    (proration, overtime, loans, benefits, this run's extra earnings, the
    country's own rules), inside a savepoint that is always rolled back, so
    nothing is written: no payslip, ledger line or liability, and no loan
    or overtime changes. An employee without a TIN is still previewed (the
    figures don't depend on it); pay_run_readiness names them, and
    validate_pay_run refuses the run until they have one. An employee who
    can't be paid at all (net pay below zero, ...) is refused by name."""
    if pay_run.status not in (PayRunStatus.DRAFT, PayRunStatus.VALIDATED):
        raise PayRunLifecycleError(
            f"pay run is {pay_run.status.value}: its payslips are already posted"
        )
    employees = list(
        db.scalars(
            select(Employee)
            .where(Employee.id.in_(pay_run.employee_ids))
            .order_by(Employee.employee_number)
        )
    )
    savepoint = db.begin_nested()
    try:
        previews = []
        for employee in employees:
            try:
                payslip = process_employee_payslip(
                    db,
                    org_id=org_id,
                    pay_run=pay_run,
                    employee=employee,
                    extra_other_earnings_minor=pay_run.extra_earnings_minor.get(
                        str(employee.id), 0
                    ),
                    require_tin=False,
                )
            except ValueError as exc:
                raise PayRunLifecycleError(
                    f"employee {employee.employee_number} can't be paid yet: {exc}"
                ) from exc
            db.flush()
            previews.append(PayslipOut.model_validate(payslip))
    finally:
        savepoint.rollback()
    db.expire_all()
    return previews


def lock_pay_run(
    db: Session, *, org_id: uuid.UUID, pay_run: PayRun, account_id: uuid.UUID
) -> PayRun:
    """validated -> locked. This is where run_pay_run actually executes and
    writes the (append-only) payslips and ledger entries — everything
    before this point was a dry run."""
    if pay_run.status != PayRunStatus.VALIDATED:
        raise PayRunLifecycleError(f"pay run is {pay_run.status.value}, not validated")

    employees = list(db.scalars(select(Employee).where(Employee.id.in_(pay_run.employee_ids))))
    run_pay_run(db, org_id=org_id, pay_run=pay_run, employees=employees)
    pay_run.locked_by = account_id
    db.add(pay_run)
    return pay_run


def mark_pay_run_paid(db: Session, *, pay_run: PayRun, account_id: uuid.UUID) -> PayRun:
    """Records confirmed disbursement. Deliberately not a status — a pay
    run is locked either way, disbursed or not, same reasoning as
    login_code being a projection rather than a state."""
    if pay_run.status != PayRunStatus.LOCKED:
        raise PayRunLifecycleError(f"pay run is {pay_run.status.value}, not locked")
    if pay_run.disbursed_at is not None:
        raise PayRunLifecycleError("this pay run has already been marked as disbursed")
    if pay_run.net_minor <= 0:
        raise PayRunLifecycleError("a pay run with no positive net pay cannot be disbursed")

    # Mark-paid is the accounting event, not just a status update: clear the
    # net-pay liability and reduce the configured cash/bank control account.
    # The source-event key makes retries safe even if a request is replayed.
    seed_default_chart_of_accounts(db, org_id=pay_run.org_id)
    cash_code = resolve_default_posting_code(
        db, org_id=pay_run.org_id, default_code="cash"
    )
    payable_code = resolve_default_posting_code(
        db, org_id=pay_run.org_id, default_code="net_pay_payable"
    )
    disbursement_date = today_lagos()
    try:
        post_journal(
            db,
            org_id=pay_run.org_id,
            entry_date=disbursement_date,
            source_type=JournalSourceType.PAYROLL_DISBURSEMENT,
            source_id=pay_run.id,
            source_event="pay_run.disbursed",
            description=f"Payroll disbursement for {pay_run.period_start}–{pay_run.period_end}",
            actor_account_id=account_id,
            lines=[
                PostingLine(payable_code, debit_minor=pay_run.net_minor),
                PostingLine(cash_code, credit_minor=pay_run.net_minor),
            ],
        )
    except ValueError as exc:
        raise PayRunLifecycleError(str(exc)) from exc

    pay_run.disbursed_at = datetime.now(UTC)
    pay_run.disbursed_by = account_id
    db.add(pay_run)
    return pay_run


def discard_pay_run_draft(db: Session, *, pay_run: PayRun) -> None:
    """draft or validated -> deleted. Safe to hard-delete: nothing is
    persisted as a Payslip/LedgerEntry before lock_pay_run runs, so there's
    nothing append-only to reverse yet."""
    if pay_run.status not in (PayRunStatus.DRAFT, PayRunStatus.VALIDATED):
        raise PayRunLifecycleError(
            f"pay run is {pay_run.status.value} — only a draft or validated run can be discarded, "
            "use reverse for a locked one"
        )
    db.delete(pay_run)


def reverse_pay_run(
    db: Session,
    *,
    org_id: uuid.UUID,
    pay_run: PayRun,
    acknowledge_filed_or_remitted: bool = False,
    actor_account_id: uuid.UUID | None = None,
) -> PayRun:
    """locked -> reversed. Payslips and ledger entries are append-only, so
    correcting a locked run means posting a compensating journal entry
    (every existing posting mirrored with debit/credit swapped) rather than
    editing or deleting anything — same discipline as every other
    correction in this codebase. The original payslips remain as a
    historical record but stop counting toward cumulative PAYE and
    outstanding loan balances (both filter on PayRun.status == LOCKED).

    Statutory liabilities already FILED or REMITTED for this run are left
    untouched — a real filing with a tax authority isn't something this
    software can safely undo. Still-PENDING ones are deleted, since they
    were never actually sent anywhere. Whether such a liability exists at
    all isn't something the caller should discover only after the reversal
    has already happened, so acknowledge_filed_or_remitted must be passed
    explicitly to proceed — see PayRunReverseBody.
    """
    if pay_run.status != PayRunStatus.LOCKED:
        raise PayRunLifecycleError(f"pay run is {pay_run.status.value}, not locked")

    liabilities = list(
        db.scalars(select(StatutoryLiability).where(StatutoryLiability.pay_run_id == pay_run.id))
    )
    acted_on = [lty for lty in liabilities if lty.status != LiabilityStatus.PENDING]
    if acted_on and not acknowledge_filed_or_remitted:
        summary = ", ".join(
            f"{liability_label(lty).lower()} ({lty.status.value})" for lty in acted_on
        )
        raise PayRunLifecycleError(
            "this run has statutory liabilities already filed or remitted with a government "
            f"authority, which this reversal cannot undo: {summary}. Pass "
            "acknowledge_filed_or_remitted=true to reverse the payroll anyway."
        )

    # One correcting journal per journal the run posted (each payslip's, and
    # the NSITF accrual's), each linked to its original through
    # reversal_of_id. Selecting by the lines' pay_run_id is deliberate: a
    # statutory remittance journal carries no pay_run_id, so money already
    # paid to an authority is never mirrored back by this reversal — the
    # payable is left in debit, which is exactly what has happened. Journals
    # that pre-date journal headers are given one on the way through.
    journal_ids = list(
        db.scalars(
            select(LedgerEntry.journal_entry_id)
            .where(LedgerEntry.pay_run_id == pay_run.id)
            .group_by(LedgerEntry.journal_entry_id)
            .order_by(func.min(LedgerEntry.created_at), LedgerEntry.journal_entry_id)
        )
    )
    reversal_date = today_lagos()
    run_label = f"{pay_run.period_start}–{pay_run.period_end}"
    for journal_id in journal_ids:
        reverse_journal(
            db,
            org_id=org_id,
            journal_id=journal_id,
            reversal_date=reversal_date,
            reason=f"pay run {run_label} reversed",
            actor_account_id=actor_account_id,
            line_description=f"reversal of pay run {run_label}",
        )

    payslip_ids = list(db.scalars(select(Payslip.id).where(Payslip.pay_run_id == pay_run.id)))
    affected_loan_ids = (
        set(
            db.scalars(
                select(LoanRepayment.loan_id).where(LoanRepayment.payslip_id.in_(payslip_ids))
            )
        )
        if payslip_ids
        else set()
    )

    db.execute(
        delete(StatutoryLiability).where(
            StatutoryLiability.pay_run_id == pay_run.id,
            StatutoryLiability.status == LiabilityStatus.PENDING,
        )
    )

    # Overtime entries this run paid out go back to APPROVED and unpaid,
    # so they're picked up by whatever pay run actually pays them next —
    # a reversal means this run never happened, not that the overtime
    # itself is void.
    for overtime_entry in db.scalars(select(Overtime).where(Overtime.pay_run_id == pay_run.id)):
        overtime_entry.status = OvertimeStatus.APPROVED
        overtime_entry.pay_run_id = None
        db.add(overtime_entry)

    # Same restoration for leave encashment paid out by this run.
    for encashment in db.scalars(
        select(LeaveEncashmentRequest).where(LeaveEncashmentRequest.pay_run_id == pay_run.id)
    ):
        encashment.status = LeaveEncashmentStatus.APPROVED
        encashment.pay_run_id = None
        db.add(encashment)

    # Flushed before recomputing loan balances below: outstanding_loan_balance
    # excludes repayments belonging to a REVERSED run, so the status change
    # must be visible to that query first, or every affected loan would
    # still look fully repaid and never get restored to ACTIVE.
    pay_run.status = PayRunStatus.REVERSED
    pay_run.reversed_at = datetime.now(UTC)
    db.add(pay_run)
    db.flush()

    for loan in db.scalars(select(Loan).where(Loan.id.in_(affected_loan_ids))):
        if loan.status == LoanStatus.PAID_OFF and outstanding_loan_balance(db, loan) > 0:
            loan.status = LoanStatus.ACTIVE
            db.add(loan)

    return pay_run
