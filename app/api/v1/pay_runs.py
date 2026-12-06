import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compliance.engine.calculate import MissingEmployeeDataError
from app.compliance.multicountry import TaxConfigurationError
from app.core.deps import get_current_employee, get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.domain.payroll.tin import MissingTinError
from app.models.employee import Employee, LifecycleState
from app.models.membership import Role
from app.models.organisation import Organisation
from app.models.pay_run import PayRun, PayRunStatus
from app.models.pay_run_variance_flag import PayRunVarianceFlag
from app.models.payslip import Payslip
from app.models.payslip_delivery import PayslipDelivery
from app.models.payslip_disbursement_record import PayslipDisbursementRecord
from app.schemas.payroll import (
    DisbursementOut,
    DisbursementOutcomeCreate,
    DisbursementOutcomeOut,
    DisbursementStatusLineOut,
    PayRunCreate,
    PayRunDisbursementReconciliationOut,
    PayRunOut,
    PayRunReadinessIssueOut,
    PayRunReverseBody,
    PayRunStatutoryChargesOut,
    PayRunValidateRequest,
    PayRunVarianceFlagOut,
    PayslipDeliveryOut,
    PayslipOut,
    StatutoryChargeOut,
)
from app.services.audit import record_audit_event
from app.services.disbursement import generate_disbursement_file
from app.services.disbursement_outcomes import (
    list_disbursement_outcomes,
    list_pay_run_disbursement_status,
    pay_run_disbursement_reconciliation,
    record_disbursement_outcome,
)
from app.services.jurisdiction import organisation_currency
from app.services.pay_run_lifecycle import (
    PayRunLifecycleError,
    discard_pay_run_draft,
    lock_pay_run,
    mark_pay_run_paid,
    preview_pay_run,
    reverse_pay_run,
    validate_pay_run,
)
from app.services.pay_run_review import pay_run_readiness, pay_run_statutory_charges
from app.services.payslip_delivery import deliver_payslip_email
from app.services.payslip_pdf import render_payslip_pdf

router = APIRouter(prefix="/pay-runs", tags=["pay-runs"])

_MANAGE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT)
# Read-only: same roles as _MANAGE plus Auditor, who must never reach a
# mutating endpoint (create/validate/lock/mark-paid/discard/reverse stay on
# _MANAGE alone).
_VIEW = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT, Role.AUDITOR)


def _get_pay_run_or_404(db: Session, pay_run_id: uuid.UUID) -> PayRun:
    pay_run = db.get(PayRun, pay_run_id)
    if pay_run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="pay run not found")
    return pay_run


def _lifecycle_conflict(exc: PayRunLifecycleError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.post("", response_model=PayRunOut, status_code=status.HTTP_201_CREATED)
def create_pay_run(
    body: PayRunCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayRun:
    """Creates a draft only — the employee set is resolved and pinned now
    (see PayRun.employee_ids) so a hire made before this run is locked
    can't silently join a run nobody reviewed them against. Nothing is
    computed or persisted as a Payslip/LedgerEntry yet; see validate_pay_run
    and lock_pay_run for the rest of the lifecycle.
    """
    query = select(Employee.id).where(Employee.lifecycle_state == LifecycleState.ACTIVE)
    if body.employee_ids is not None:
        query = query.where(Employee.id.in_(body.employee_ids))
    employee_ids = list(db.scalars(query))
    if not employee_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="no active employees to pay"
        )

    if any(amount < 0 for amount in body.extra_earnings_by_employee.values()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="extra earnings must not be negative"
        )
    employee_id_set = set(employee_ids)
    unknown_ids = [
        str(employee_id)
        for employee_id in body.extra_earnings_by_employee
        if employee_id not in employee_id_set
    ]
    if unknown_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"extra earnings given for employee(s) not in this run: {', '.join(unknown_ids)}",
        )

    pay_run = PayRun(
        org_id=claims.org_id,
        period_start=body.period_start,
        period_end=body.period_end,
        frequency=body.frequency,
        run_type=body.run_type,
        employee_ids=employee_ids,
        extra_earnings_minor={
            str(employee_id): amount
            for employee_id, amount in body.extra_earnings_by_employee.items()
            if amount > 0
        },
    )
    db.add(pay_run)
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="pay_run.create",
        entity_type="pay_run",
        entity_id=pay_run.id,
        metadata={
            "employee_count": len(employee_ids),
            "period_start": body.period_start.isoformat(),
            "period_end": body.period_end.isoformat(),
        },
    )
    return pay_run


@router.post("/{pay_run_id}/validate", response_model=PayRunOut)
def validate_pay_run_endpoint(
    pay_run_id: uuid.UUID,
    body: PayRunValidateRequest,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayRun:
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    try:
        validate_pay_run(db, pay_run=pay_run, override_variance=body.override_variance)
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="pay_run.validate",
        entity_type="pay_run",
        entity_id=pay_run.id,
        metadata={"override_variance": body.override_variance},
    )
    return pay_run


@router.get("/{pay_run_id}/preview", response_model=list[PayslipOut])
def preview_pay_run_endpoint(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> list[PayslipOut]:
    """What each payslip in a draft or validated run will be, before it's
    posted. Nothing is written (see preview_pay_run). Read-only, including for auditors."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    try:
        return preview_pay_run(db, org_id=claims.org_id, pay_run=pay_run)
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc


@router.get("/{pay_run_id}/readiness", response_model=list[PayRunReadinessIssueOut])
def pay_run_readiness_endpoint(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> list[PayRunReadinessIssueOut]:
    """Who in the run can't be paid yet (blocker: validation refuses the run)
    and whose payslip or payment won't reach them (warning)."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    return [
        PayRunReadinessIssueOut.model_validate(issue)
        for issue in pay_run_readiness(db, pay_run=pay_run)
    ]


@router.get("/{pay_run_id}/statutory-charges", response_model=PayRunStatutoryChargesOut)
def pay_run_statutory_charges_endpoint(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> PayRunStatutoryChargesOut:
    """PAYE, pension, NHF, NSITF (or a country's own schemes) for the run,
    each split into the employees' and the employer's share, with who it's
    paid to and when. Worked out from the preview until the run is posted."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    try:
        preview = (
            preview_pay_run(db, org_id=claims.org_id, pay_run=pay_run)
            if pay_run.status in (PayRunStatus.DRAFT, PayRunStatus.VALIDATED)
            else None
        )
        result = pay_run_statutory_charges(
            db, org_id=claims.org_id, pay_run=pay_run, preview=preview
        )
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc
    return PayRunStatutoryChargesOut(
        basis=result.basis,
        charges=[
            StatutoryChargeOut(
                scheme=charge.scheme,
                name=charge.name,
                state=charge.state,
                employee_minor=charge.employee_minor,
                employer_minor=charge.employer_minor,
                total_minor=charge.total_minor,
                base_minor=charge.base_minor,
                authority=charge.authority,
                due_date=charge.due_date,
            )
            for charge in result.charges
        ],
        employee_deductions_minor=sum(charge.employee_minor for charge in result.charges),
        employer_costs_minor=sum(charge.employer_minor for charge in result.charges),
        note=result.note,
    )


@router.get("/{pay_run_id}/variance-flags", response_model=list[PayRunVarianceFlagOut])
def list_variance_flags(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> list[PayRunVarianceFlag]:
    return list(
        db.scalars(
            select(PayRunVarianceFlag)
            .where(PayRunVarianceFlag.pay_run_id == pay_run_id)
            .order_by(PayRunVarianceFlag.created_at)
        )
    )


@router.post("/{pay_run_id}/lock", response_model=PayRunOut)
def lock_pay_run_endpoint(
    pay_run_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayRun:
    """This is where payslips and ledger entries actually get written
    (see lock_pay_run/run_pay_run) — everything before this point was a
    dry run."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    try:
        lock_pay_run(db, org_id=claims.org_id, pay_run=pay_run, account_id=claims.account_id)
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc
    except MissingTinError as exc:
        # A TIN removed after the run was validated.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="an employee in this run no longer has a valid TIN; validate the run again",
        ) from exc
    except (TaxConfigurationError, MissingEmployeeDataError):
        raise  # app.main's handlers explain what's missing
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="pay_run.lock",
        entity_type="pay_run",
        entity_id=pay_run.id,
        metadata={"employee_count": pay_run.employee_count, "gross_minor": pay_run.gross_minor},
    )

    payslip_ids = list(db.scalars(select(Payslip.id).where(Payslip.pay_run_id == pay_run.id)))

    # Committed explicitly here, before scheduling background tasks, rather
    # than left to get_tenant_db's implicit commit-on-teardown: with
    # RequestIdMiddleware in the stack (Starlette's BaseHTTPMiddleware,
    # which runs the inner app in a separate task group), a scheduled
    # background task can start before a yield-dependency's teardown is
    # guaranteed to have committed — a background task opening its own
    # session could then fail to see the very payslips just created here.
    db.commit()

    for payslip_id in payslip_ids:
        background_tasks.add_task(
            deliver_payslip_email,
            org_id=claims.org_id,
            account_id=claims.account_id,
            role=claims.role,
            payslip_id=payslip_id,
        )
    return pay_run


@router.post("/{pay_run_id}/mark-paid", response_model=PayRunOut)
def mark_pay_run_paid_endpoint(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayRun:
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    try:
        mark_pay_run_paid(db, pay_run=pay_run, account_id=claims.account_id)
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="pay_run.mark_paid",
        entity_type="pay_run",
        entity_id=pay_run.id,
    )
    return pay_run


@router.post("/{pay_run_id}/discard", status_code=status.HTTP_204_NO_CONTENT)
def discard_pay_run_endpoint(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> None:
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    try:
        discard_pay_run_draft(db, pay_run=pay_run)
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="pay_run.discard",
        entity_type="pay_run",
        entity_id=pay_run_id,
    )


@router.post("/{pay_run_id}/reverse", response_model=PayRunOut)
def reverse_pay_run_endpoint(
    pay_run_id: uuid.UUID,
    body: PayRunReverseBody | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayRun:
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    acknowledge_filed_or_remitted = body.acknowledge_filed_or_remitted if body else False
    try:
        reverse_pay_run(
            db,
            org_id=claims.org_id,
            pay_run=pay_run,
            acknowledge_filed_or_remitted=acknowledge_filed_or_remitted,
            actor_account_id=claims.account_id,
        )
    except PayRunLifecycleError as exc:
        raise _lifecycle_conflict(exc) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="pay_run.reverse",
        entity_type="pay_run",
        entity_id=pay_run.id,
        metadata={"acknowledge_filed_or_remitted": acknowledge_filed_or_remitted},
    )
    return pay_run


@router.get("", response_model=list[PayRunOut])
def list_pay_runs(
    db: Session = Depends(get_tenant_db), _claims: TokenClaims = Depends(_VIEW)
) -> list[PayRun]:
    return list(db.scalars(select(PayRun).order_by(PayRun.period_end.desc())))


@router.get("/me/payslips", response_model=list[PayslipOut])
def list_my_payslips(
    db: Session = Depends(get_tenant_db), employee: Employee = Depends(get_current_employee)
) -> list[Payslip]:
    """Registered ahead of /{pay_run_id} so 'me' is never captured as a
    (invalid) pay_run_id path parameter."""
    return list(
        db.scalars(
            select(Payslip)
            .where(Payslip.employee_id == employee.id)
            .order_by(Payslip.period_end.desc())
        )
    )


def _payslip_pdf_response(db: Session, payslip: Payslip) -> Response:
    employee = db.get(Employee, payslip.employee_id)
    organisation = db.get(Organisation, payslip.org_id)
    if employee is None or organisation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    pdf_bytes = render_payslip_pdf(organisation=organisation, employee=employee, payslip=payslip)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="payslip-{payslip.period_end}.pdf"'},
    )


@router.get("/me/payslips/{payslip_id}/pdf")
def download_my_payslip_pdf(
    payslip_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    employee: Employee = Depends(get_current_employee),
) -> Response:
    payslip = db.get(Payslip, payslip_id)
    if payslip is None or payslip.employee_id != employee.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    return _payslip_pdf_response(db, payslip)


@router.get("/{pay_run_id}", response_model=PayRunOut)
def get_pay_run(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> PayRun:
    return _get_pay_run_or_404(db, pay_run_id)


@router.get("/{pay_run_id}/payslips", response_model=list[PayslipOut])
def list_payslips_for_pay_run(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> list[Payslip]:
    return list(db.scalars(select(Payslip).where(Payslip.pay_run_id == pay_run_id)))


@router.get("/{pay_run_id}/payslips/{payslip_id}/pdf")
def download_payslip_pdf(
    pay_run_id: uuid.UUID,
    payslip_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> Response:
    payslip = db.get(Payslip, payslip_id)
    if payslip is None or payslip.pay_run_id != pay_run_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    return _payslip_pdf_response(db, payslip)


@router.get(
    "/{pay_run_id}/payslips/{payslip_id}/deliveries", response_model=list[PayslipDeliveryOut]
)
def list_payslip_deliveries(
    pay_run_id: uuid.UUID,
    payslip_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> list[PayslipDelivery]:
    payslip = db.get(Payslip, payslip_id)
    if payslip is None or payslip.pay_run_id != pay_run_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    return list(
        db.scalars(
            select(PayslipDelivery)
            .where(PayslipDelivery.payslip_id == payslip_id)
            .order_by(PayslipDelivery.created_at.desc())
        )
    )


@router.post("/{pay_run_id}/payslips/{payslip_id}/resend", status_code=status.HTTP_202_ACCEPTED)
def resend_payslip_email(
    pay_run_id: uuid.UUID,
    payslip_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> None:
    payslip = db.get(Payslip, payslip_id)
    if payslip is None or payslip.pay_run_id != pay_run_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    background_tasks.add_task(
        deliver_payslip_email,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        payslip_id=payslip_id,
    )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payslip.resend_email",
        entity_type="payslip",
        entity_id=payslip.id,
    )


@router.get("/{pay_run_id}/disbursement", response_model=DisbursementOut)
def get_disbursement_file(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> DisbursementOut:
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    if pay_run.status != PayRunStatus.LOCKED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"pay run is {pay_run.status.value}, not locked — nothing to disburse yet",
        )
    result = generate_disbursement_file(
        db, pay_run_id=pay_run_id, currency=organisation_currency(db, claims.org_id)
    )
    return DisbursementOut(
        csv_content=result.csv_content,
        total_minor=result.total_minor,
        skipped_employee_numbers=list(result.skipped_employee_numbers),
    )


@router.get(
    "/{pay_run_id}/disbursement-status",
    response_model=list[DisbursementStatusLineOut],
)
def list_pay_run_disbursement_status_endpoint(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> list[DisbursementStatusLineOut]:
    """Current settlement state and retry count for every employee in a run."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    if pay_run.status != PayRunStatus.LOCKED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="disbursement status is available only for a locked pay run",
        )
    return [
        DisbursementStatusLineOut.model_validate(row)
        for row in list_pay_run_disbursement_status(db, pay_run_id=pay_run_id)
    ]



@router.get(
    "/{pay_run_id}/disbursement-reconciliation",
    response_model=PayRunDisbursementReconciliationOut,
)
def get_pay_run_disbursement_reconciliation(
    pay_run_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> PayRunDisbursementReconciliationOut:
    """Settlement totals and outstanding employee-level exceptions for a locked run."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    if pay_run.status != PayRunStatus.LOCKED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="disbursement reconciliation is available only for a locked pay run",
        )
    return PayRunDisbursementReconciliationOut.model_validate(
        pay_run_disbursement_reconciliation(db, pay_run_id=pay_run_id)
    )


@router.post(
    "/{pay_run_id}/payslips/{payslip_id}/disbursement-outcome",
    response_model=DisbursementOutcomeOut,
    status_code=status.HTTP_201_CREATED,
)
def record_payslip_disbursement_outcome(
    pay_run_id: uuid.UUID,
    payslip_id: uuid.UUID,
    body: DisbursementOutcomeCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayslipDisbursementRecord:
    """generate_disbursement_file only produces the file to hand to a bank
    — there's no live bank API in this codebase to confirm settlement
    automatically, so this is where an operator records what actually
    happened after sending it."""
    pay_run = _get_pay_run_or_404(db, pay_run_id)
    if pay_run.status != PayRunStatus.LOCKED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="disbursement outcomes can be recorded only for a locked pay run",
        )
    payslip = db.get(Payslip, payslip_id)
    if payslip is None or payslip.pay_run_id != pay_run_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    record = record_disbursement_outcome(
        db,
        org_id=claims.org_id,
        payslip_id=payslip_id,
        status=body.status,
        recorded_by=claims.account_id,
        reference=body.reference,
        note=body.note,
    )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payslip.disbursement_outcome",
        entity_type="payslip",
        entity_id=payslip_id,
        metadata={"status": body.status.value},
    )
    return record


@router.get(
    "/{pay_run_id}/payslips/{payslip_id}/disbursement-outcomes",
    response_model=list[DisbursementOutcomeOut],
)
def list_payslip_disbursement_outcomes(
    pay_run_id: uuid.UUID,
    payslip_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_VIEW),
) -> list[PayslipDisbursementRecord]:
    payslip = db.get(Payslip, payslip_id)
    if payslip is None or payslip.pay_run_id != pay_run_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="payslip not found")
    return list_disbursement_outcomes(db, payslip_id=payslip_id)
