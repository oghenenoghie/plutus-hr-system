import csv
import io
import uuid
from datetime import date
from typing import Any, cast

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.models.audit_log import AuditLog
from app.models.bank_reconciliation_adjustment import (
    BankReconciliationAdjustment,
    BankReconciliationAdjustmentReversal,
)
from app.models.bank_reconciliation_session import BankReconciliationSession
from app.models.bank_statement_line import BankStatementLine
from app.models.company_bank_account import CompanyBankAccount
from app.models.membership import Role
from app.models.payroll_reconciliation_exception import PayrollReconciliationException
from app.schemas.audit import AuditLogOut
from app.schemas.bank_statement_line_allocation import BankStatementLineAllocate
from app.schemas.company_bank_account import (
    BankOpeningBalanceCreate,
    BankReconciliationAdjustmentCreate,
    BankReconciliationAdjustmentOut,
    BankReconciliationAdjustmentReversalOut,
    BankReconciliationAdjustmentReverse,
    BankReconciliationSessionCreate,
    BankReconciliationSessionOut,
    BankStatementImportResult,
    BankStatementLineCreate,
    BankStatementLineMatch,
    BankStatementLineOut,
    CompanyBankAccountCreate,
    CompanyBankAccountOut,
    ReconciliationSummaryOut,
)
from app.schemas.payroll_match_suggestions import PayrollMatchSuggestionOut
from app.schemas.payroll_operational_report import PayrollOperationalReportOut
from app.schemas.payroll_operations_report import PayrollOperationsReportOut
from app.schemas.payroll_reconciliation import (
    PayrollReconciliationSummaryOut,
    PayrollStatementAllocationCreate,
    PayrollStatementAllocationOut,
)
from app.schemas.payroll_reconciliation_exceptions import (
    PayrollReconciliationExceptionOut,
    PayrollReconciliationExceptionResolve,
    PayrollReconciliationExceptionSummaryOut,
)
from app.services.audit import record_audit_event
from app.services.bank_reconciliation import (
    create_statement_line,
    list_statement_lines,
    match_line,
    reconciliation_summary,
    unmatch_line,
)
from app.services.bank_reconciliation_adjustments import (
    create_reconciliation_adjustment,
    list_reconciliation_adjustments,
    reverse_reconciliation_adjustment,
)
from app.services.bank_reconciliation_report import build_reconciliation_csv
from app.services.bank_reconciliation_sessions import (
    complete_reconciliation_session,
    create_reconciliation_session,
    list_reconciliation_sessions,
)
from app.services.bank_statement_import import import_statement_file
from app.services.bank_statement_line_allocations import allocate_statement_line
from app.services.company_bank_accounts import (
    list_company_bank_accounts,
    post_bank_opening_balance,
    register_company_bank_account,
)
from app.services.payroll_match_suggestions import payroll_match_suggestions
from app.services.payroll_operational_report import build_payroll_operational_report
from app.services.payroll_operations_report import payroll_operations_report
from app.services.payroll_reconciliation import (
    allocate_payroll_statement_line,
    payroll_reconciliation_summary,
)
from app.services.payroll_reconciliation_exceptions import (
    list_payroll_reconciliation_exceptions,
    refresh_payroll_reconciliation_exceptions,
    resolve_payroll_reconciliation_exception,
    summarize_payroll_reconciliation_exceptions,
)

router = APIRouter(prefix="/company-bank-accounts", tags=["accounting"])

_MANAGE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT)


@router.get(
    "/{bank_account_id}/payroll-operations-report",
    response_model=PayrollOperationsReportOut,
)
def get_payroll_operations_report(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayrollOperationsReportOut:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    report = payroll_operations_report(db, org_id=claims.org_id, bank_account_id=bank_account.id)
    return PayrollOperationsReportOut.model_validate(report)


@router.get("/{bank_account_id}/payroll-operations-report/export")
def export_payroll_operations_report(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Response:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    report = payroll_operations_report(db, org_id=claims.org_id, bank_account_id=bank_account.id)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["metric", "value"])
    for key, value in report.items():
        writer.writerow([key, value.isoformat() if hasattr(value, "isoformat") else value])
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payroll_reconciliation.operations_report_exported",
        entity_type="company_bank_account",
        entity_id=bank_account.id,
        metadata={"format": "csv", "bank_account_id": str(bank_account.id)},
    )
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=payroll-operations-{bank_account.id}.csv"
        },
    )


@router.get(
    "/{bank_account_id}/payroll-audit-history",
    response_model=list[AuditLogOut],
)
def get_payroll_audit_history(
    bank_account_id: uuid.UUID,
    limit: int = Query(default=100, gt=0, le=500),
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[AuditLog]:
    """Return payroll reconciliation events for one tenant-owned bank account."""
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    bounded_limit = max(1, min(limit, 500))
    query = (
        select(AuditLog)
        .where(
            AuditLog.org_id == claims.org_id,
            AuditLog.event_metadata.contains({"bank_account_id": str(bank_account.id)}),
            AuditLog.action.in_(
                [
                    "payroll_reconciliation.statement_line_classified",
                    "payroll_reconciliation.statement_line_allocated",
                    "payroll_reconciliation.exception_resolved",
                    "payroll_reconciliation.exceptions_exported",
                    "payroll_reconciliation.operations_report_exported",
                    "bank_reconciliation.session_completed",
                ]
            ),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(bounded_limit)
    )
    return list(db.scalars(query))


def _get_bank_account_or_404(db: Session, bank_account_id: uuid.UUID) -> CompanyBankAccount:
    bank_account = db.get(CompanyBankAccount, bank_account_id)
    if bank_account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bank account not found")
    return bank_account


def _get_statement_line_or_404(
    db: Session, bank_account: CompanyBankAccount, line_id: uuid.UUID
) -> BankStatementLine:
    line = db.get(BankStatementLine, line_id)
    if line is None or line.bank_account_id != bank_account.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="statement line not found"
        )
    return line


@router.post("", response_model=CompanyBankAccountOut, status_code=status.HTTP_201_CREATED)
def create_bank_account(
    body: CompanyBankAccountCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> CompanyBankAccount:
    try:
        return register_company_bank_account(db, org_id=claims.org_id, **body.model_dump())
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="a bank account with this number already exists",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("", response_model=list[CompanyBankAccountOut])
def list_bank_accounts(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_MANAGE)
) -> list[CompanyBankAccount]:
    return list_company_bank_accounts(db, org_id=claims.org_id)


@router.get("/{bank_account_id}", response_model=CompanyBankAccountOut)
def get_bank_account(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> CompanyBankAccount:
    return _get_bank_account_or_404(db, bank_account_id)


@router.post("/{bank_account_id}/opening-balance", response_model=CompanyBankAccountOut)
def create_opening_balance(
    bank_account_id: uuid.UUID,
    body: BankOpeningBalanceCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> CompanyBankAccount:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        result = post_bank_opening_balance(
            db,
            bank_account,
            amount_minor=body.amount_minor,
            opening_date=body.opening_date,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="company_bank_account.opening_balance",
        entity_type="company_bank_account",
        entity_id=bank_account.id,
        metadata={"amount_minor": body.amount_minor, "opening_date": body.opening_date.isoformat()},
    )
    return result


@router.post(
    "/{bank_account_id}/statement-lines",
    response_model=BankStatementLineOut,
    status_code=status.HTTP_201_CREATED,
)
def create_line(
    bank_account_id: uuid.UUID,
    body: BankStatementLineCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankStatementLine:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        line = create_statement_line(db, bank_account, body)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.statement_line_created",
        entity_type="bank_statement_line",
        entity_id=line.id,
        metadata={"bank_account_id": str(bank_account.id), "amount_minor": line.amount_minor},
    )
    return line


@router.get("/{bank_account_id}/statement-lines", response_model=list[BankStatementLineOut])
def get_lines(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> list[BankStatementLine]:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    return list_statement_lines(db, bank_account)


@router.post(
    "/{bank_account_id}/statement-lines/{line_id}/match", response_model=BankStatementLineOut
)
def match(
    bank_account_id: uuid.UUID,
    line_id: uuid.UUID,
    body: BankStatementLineMatch,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankStatementLine:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    line = _get_statement_line_or_404(db, bank_account, line_id)
    try:
        matched = match_line(db, line, bank_account, ledger_entry_id=body.ledger_entry_id)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="this ledger entry is already matched to another statement line",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.statement_line_matched",
        entity_type="bank_statement_line",
        entity_id=matched.id,
        metadata={"ledger_entry_id": str(body.ledger_entry_id)},
    )
    return matched


@router.post(
    "/{bank_account_id}/statement-lines/{line_id}/allocate",
    response_model=BankStatementLineOut,
)
def allocate_line(
    bank_account_id: uuid.UUID,
    line_id: uuid.UUID,
    body: BankStatementLineAllocate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankStatementLine:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        result = allocate_statement_line(
            db,
            line_id=line_id,
            bank_account=bank_account,
            allocations=[(item.ledger_entry_id, item.allocated_minor) for item in body.allocations],
            actor_account_id=claims.account_id,
        )
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="one or more ledger entries are already allocated to another statement line",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.statement_line_allocated",
        entity_type="bank_statement_line",
        entity_id=result.id,
        metadata={
            "allocations": [
                {
                    "ledger_entry_id": str(item.ledger_entry_id),
                    "allocated_minor": item.allocated_minor,
                }
                for item in body.allocations
            ]
        },
    )
    return result


@router.post(
    "/{bank_account_id}/statement-lines/{line_id}/unmatch", response_model=BankStatementLineOut
)
def unmatch(
    bank_account_id: uuid.UUID,
    line_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankStatementLine:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    line = _get_statement_line_or_404(db, bank_account, line_id)
    previous_ledger_entry_id = line.matched_ledger_entry_id
    try:
        result = unmatch_line(db, line)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.statement_line_unmatched",
        entity_type="bank_statement_line",
        entity_id=result.id,
        metadata={"previous_ledger_entry_id": str(previous_ledger_entry_id)},
    )
    return result


@router.post(
    "/{bank_account_id}/statement-lines/import",
    response_model=BankStatementImportResult,
)
async def import_bank_statement(
    bank_account_id: uuid.UUID,
    file: UploadFile = File(...),
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankStatementImportResult:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    content = await file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="statement file exceeds 10 MB",
        )
    try:
        imported, duplicates = import_statement_file(
            db, bank_account, filename=file.filename or "", content=content
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.statement_file_imported",
        entity_type="company_bank_account",
        entity_id=bank_account.id,
        metadata={
            "filename": file.filename,
            "imported": len(imported),
            "duplicates": duplicates,
        },
    )
    return BankStatementImportResult(
        imported=len(imported),
        duplicates=duplicates,
        lines=[BankStatementLineOut.model_validate(line) for line in imported],
    )


@router.get("/{bank_account_id}/reconciliation", response_model=ReconciliationSummaryOut)
def get_reconciliation(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> ReconciliationSummaryOut:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    return reconciliation_summary(db, bank_account)


@router.get("/{bank_account_id}/reconciliation/export")
def export_reconciliation(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Response:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    report = build_reconciliation_csv(db, bank_account)
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.report_exported",
        entity_type="company_bank_account",
        entity_id=bank_account.id,
        metadata={"format": "csv"},
    )
    filename = f"bank-reconciliation-{bank_account.id}.csv"
    return Response(
        content=report,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/{bank_account_id}/reconciliation-sessions",
    response_model=list[BankReconciliationSessionOut],
)
def get_reconciliation_sessions(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> list[BankReconciliationSession]:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    return list_reconciliation_sessions(db, bank_account)


@router.post(
    "/{bank_account_id}/reconciliation-sessions",
    response_model=BankReconciliationSessionOut,
    status_code=status.HTTP_201_CREATED,
)
def create_reconciliation(
    bank_account_id: uuid.UUID,
    body: BankReconciliationSessionCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankReconciliationSession:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        session = create_reconciliation_session(
            db,
            bank_account,
            start_date=body.statement_start_date,
            end_date=body.statement_end_date,
            opening_balance_minor=body.opening_balance_minor,
            closing_balance_minor=body.closing_balance_minor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.session_created",
        entity_type="bank_reconciliation_session",
        entity_id=session.id,
        metadata={
            "start_date": body.statement_start_date.isoformat(),
            "end_date": body.statement_end_date.isoformat(),
        },
    )
    return session


@router.post(
    "/{bank_account_id}/reconciliation-sessions/{session_id}/complete",
    response_model=BankReconciliationSessionOut,
)
def complete_reconciliation(
    bank_account_id: uuid.UUID,
    session_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankReconciliationSession:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        session = complete_reconciliation_session(
            db,
            bank_account,
            session_id=session_id,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.session_completed",
        entity_type="bank_reconciliation_session",
        entity_id=session.id,
        metadata={
            "bank_account_id": str(bank_account.id),
            "closing_balance_minor": session.closing_balance_minor,
        },
    )
    return session


@router.get(
    "/{bank_account_id}/reconciliation-sessions/{session_id}/adjustments",
    response_model=list[BankReconciliationAdjustmentOut],
)
def get_reconciliation_adjustments(
    bank_account_id: uuid.UUID,
    session_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> list[BankReconciliationAdjustmentOut]:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    rows = list_reconciliation_adjustments(db, bank_account, session_id)
    return [
        BankReconciliationAdjustmentOut.model_validate(adjustment).model_copy(
            update={"reversed": reversed_flag}
        )
        for adjustment, reversed_flag in rows
    ]


@router.post(
    "/{bank_account_id}/reconciliation-sessions/{session_id}/adjustments",
    response_model=BankReconciliationAdjustmentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_reconciliation_adjustment_route(
    bank_account_id: uuid.UUID,
    session_id: uuid.UUID,
    body: BankReconciliationAdjustmentCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankReconciliationAdjustment:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        adjustment = create_reconciliation_adjustment(
            db,
            bank_account,
            session_id=session_id,
            statement_date=body.statement_date,
            amount_minor=body.amount_minor,
            offset_account_code=body.offset_account_code,
            reason=body.reason,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.adjustment_created",
        entity_type="bank_reconciliation_adjustment",
        entity_id=adjustment.id,
        metadata={
            "amount_minor": adjustment.amount_minor,
            "offset_account_code": adjustment.offset_account_code,
            "journal_entry_id": str(adjustment.journal_entry_id),
        },
    )
    return adjustment


@router.post(
    "/{bank_account_id}/reconciliation-sessions/{session_id}/adjustments/{adjustment_id}/reverse",
    response_model=BankReconciliationAdjustmentReversalOut,
)
def reverse_reconciliation_adjustment_route(
    bank_account_id: uuid.UUID,
    session_id: uuid.UUID,
    adjustment_id: uuid.UUID,
    body: BankReconciliationAdjustmentReverse,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankReconciliationAdjustmentReversal:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        reversal = reverse_reconciliation_adjustment(
            db,
            bank_account,
            session_id=session_id,
            adjustment_id=adjustment_id,
            reversal_date=body.reversal_date,
            reason=body.reason,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bank_reconciliation.adjustment_reversed",
        entity_type="bank_reconciliation_adjustment",
        entity_id=adjustment_id,
        metadata={
            "reversal_journal_entry_id": str(reversal.reversal_journal_entry_id),
            "reason": reversal.reversal_reason,
        },
    )
    return reversal


@router.post(
    "/{bank_account_id}/statement-lines/{line_id}/payroll-allocations",
    response_model=PayrollStatementAllocationOut,
    status_code=status.HTTP_201_CREATED,
)
def allocate_payroll_payment(
    bank_account_id: uuid.UUID,
    line_id: uuid.UUID,
    body: PayrollStatementAllocationCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayrollStatementAllocationOut:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    line = _get_statement_line_or_404(db, bank_account, line_id)
    try:
        allocation = allocate_payroll_statement_line(
            db,
            org_id=claims.org_id,
            statement_line_id=line.id,
            payslip_id=body.payslip_id,
            allocated_minor=body.allocated_minor,
            actor_account_id=claims.account_id,
        )
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="this payslip is already allocated from this statement line",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payroll_reconciliation.statement_line_allocated",
        entity_type="payroll_statement_allocation",
        entity_id=allocation.id,
        metadata={
            "bank_account_id": str(bank_account.id),
            "statement_line_id": str(line.id),
            "payslip_id": str(body.payslip_id),
            "allocated_minor": body.allocated_minor,
        },
    )
    return PayrollStatementAllocationOut.model_validate(allocation)


@router.get(
    "/{bank_account_id}/payroll-reconciliation",
    response_model=PayrollReconciliationSummaryOut,
)
def get_payroll_reconciliation(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayrollReconciliationSummaryOut:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    result = payroll_reconciliation_summary(
        db, org_id=claims.org_id, bank_account_id=bank_account.id
    )
    return PayrollReconciliationSummaryOut.model_validate(result)


@router.get(
    "/{bank_account_id}/payroll-exceptions",
    response_model=list[PayrollReconciliationExceptionOut],
)
def get_payroll_exceptions(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[PayrollReconciliationExceptionOut]:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    exceptions = list_payroll_reconciliation_exceptions(
        db, org_id=claims.org_id, bank_account_id=bank_account.id
    )
    return [PayrollReconciliationExceptionOut.model_validate(item) for item in exceptions]


@router.get(
    "/{bank_account_id}/payroll-exceptions/summary",
    response_model=PayrollReconciliationExceptionSummaryOut,
)
def get_payroll_exception_summary(
    bank_account_id: uuid.UUID,
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayrollReconciliationExceptionSummaryOut:
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    summary = summarize_payroll_reconciliation_exceptions(
        db,
        org_id=claims.org_id,
        bank_account_id=bank_account.id,
        start_date=start_date,
        end_date=end_date,
    )
    return PayrollReconciliationExceptionSummaryOut.model_validate(summary)


@router.get("/{bank_account_id}/payroll-exceptions/export")
def export_payroll_exceptions(
    bank_account_id: uuid.UUID,
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Response:
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    exceptions_query = (
        select(PayrollReconciliationException)
        .join(
            BankStatementLine,
            BankStatementLine.id == PayrollReconciliationException.statement_line_id,
        )
        .where(
            PayrollReconciliationException.org_id == claims.org_id,
            PayrollReconciliationException.bank_account_id == bank_account.id,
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
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "exception_id",
            "statement_line_id",
            "type",
            "description",
            "amount_minor",
            "status",
            "resolution_note",
            "resolved_at",
        ]
    )
    for item in exceptions:
        writer.writerow(
            [
                str(item.id),
                str(item.statement_line_id),
                item.exception_type,
                item.description,
                item.amount_minor,
                item.status,
                item.resolution_note or "",
                item.resolved_at.isoformat() if item.resolved_at else "",
            ]
        )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payroll_reconciliation.exceptions_exported",
        entity_type="company_bank_account",
        entity_id=bank_account.id,
        metadata={
            "format": "csv",
            "row_count": len(exceptions),
            "bank_account_id": str(bank_account.id),
        },
    )
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=payroll-exceptions-{bank_account.id}.csv"
        },
    )


@router.post(
    "/{bank_account_id}/payroll-exceptions/refresh",
    response_model=list[PayrollReconciliationExceptionOut],
)
def refresh_payroll_exceptions(
    bank_account_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[PayrollReconciliationExceptionOut]:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    exceptions = refresh_payroll_reconciliation_exceptions(
        db, org_id=claims.org_id, bank_account_id=bank_account.id
    )
    return [PayrollReconciliationExceptionOut.model_validate(item) for item in exceptions]


@router.post(
    "/{bank_account_id}/payroll-exceptions/{exception_id}/resolve",
    response_model=PayrollReconciliationExceptionOut,
)
def resolve_payroll_exception(
    bank_account_id: uuid.UUID,
    exception_id: uuid.UUID,
    body: PayrollReconciliationExceptionResolve,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayrollReconciliationExceptionOut:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    try:
        exception = resolve_payroll_reconciliation_exception(
            db,
            org_id=claims.org_id,
            bank_account_id=bank_account.id,
            exception_id=exception_id,
            actor_account_id=claims.account_id,
            resolution_note=body.resolution_note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payroll_reconciliation.exception_resolved",
        entity_type="payroll_reconciliation_exception",
        entity_id=exception.id,
        metadata={
            "exception_type": exception.exception_type,
            "resolution_note": exception.resolution_note,
            "bank_account_id": str(bank_account.id),
        },
    )
    return PayrollReconciliationExceptionOut.model_validate(exception)


@router.get(
    "/{bank_account_id}/statement-lines/{line_id}/payroll-match-suggestions",
    response_model=list[PayrollMatchSuggestionOut],
)
def get_payroll_match_suggestions(
    bank_account_id: uuid.UUID,
    line_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[PayrollMatchSuggestionOut]:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    line = _get_statement_line_or_404(db, bank_account, line_id)
    try:
        suggestions = payroll_match_suggestions(db, org_id=claims.org_id, statement_line=line)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return [PayrollMatchSuggestionOut.model_validate(item) for item in suggestions]


@router.post(
    "/{bank_account_id}/statement-lines/{line_id}/classify-payroll",
    response_model=BankStatementLineOut,
)
def classify_payroll_statement_line(
    bank_account_id: uuid.UUID,
    line_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BankStatementLine:
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    line = _get_statement_line_or_404(db, bank_account, line_id)
    if line.amount_minor >= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="only outgoing bank statement lines can be classified as payroll",
        )
    line.is_payroll = True
    db.add(line)
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payroll_reconciliation.statement_line_classified",
        entity_type="bank_statement_line",
        entity_id=line.id,
        metadata={"bank_account_id": str(bank_account.id), "amount_minor": line.amount_minor},
    )
    return line


@router.get(
    "/{bank_account_id}/payroll-operational-report",
    response_model=PayrollOperationalReportOut,
)
def get_payroll_operational_report(
    bank_account_id: uuid.UUID,
    start_date: date,
    end_date: date,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> PayrollOperationalReportOut:
    if start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    report = build_payroll_operational_report(
        db,
        org_id=claims.org_id,
        bank_account_id=bank_account.id,
        start_date=start_date,
        end_date=end_date,
    )
    return PayrollOperationalReportOut.model_validate(report)


@router.get("/{bank_account_id}/payroll-operational-report/export")
def export_payroll_operational_report(
    bank_account_id: uuid.UUID,
    start_date: date,
    end_date: date,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Response:
    if start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )
    bank_account = _get_bank_account_or_404(db, bank_account_id)
    report = build_payroll_operational_report(
        db,
        org_id=claims.org_id,
        bank_account_id=bank_account.id,
        start_date=start_date,
        end_date=end_date,
    )
    report_lines = cast(list[dict[str, Any]], report["lines"])
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "statement_line_id",
            "statement_date",
            "description",
            "statement_amount_minor",
            "allocated_minor",
            "unallocated_minor",
            "settlement_status",
            "open_exception_count",
        ]
    )
    for line in report_lines:
        description = str(line["description"] or "")
        if description[:1] in ("=", "+", "-", "@", "\t", "\r"):
            description = "'" + description
        writer.writerow(
            [
                str(line["statement_line_id"]),
                line["statement_date"].isoformat(),
                description,
                line["statement_amount_minor"],
                line["allocated_minor"],
                line["unallocated_minor"],
                line["settlement_status"],
                line["open_exception_count"],
            ]
        )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="payroll_reconciliation.operational_report_exported",
        entity_type="company_bank_account",
        entity_id=bank_account.id,
        metadata={
            "format": "csv",
            "row_count": len(report_lines),
            "bank_account_id": str(bank_account.id),
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
    )
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                f"attachment; filename=payroll-operational-report-{bank_account.id}.csv"
            )
        },
    )
