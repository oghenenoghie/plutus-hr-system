import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_current_claims, get_current_employee, get_tenant_db, require_roles
from app.core.security import TokenClaims
from app.domain.payroll.loans import LoanEligibilityError
from app.models.approval import ApprovalRequestType
from app.models.employee import Employee
from app.models.loan import Loan, LoanStatus
from app.models.membership import Role
from app.schemas.loans import LoanCreate, LoanOut
from app.services.approvals import decide, get_or_create_instance
from app.services.audit import record_audit_event
from app.services.loans import ActiveLoanExistsError, cancel_loan, disburse_loan, request_loan
from app.services.payroll import outstanding_loan_balance

router = APIRouter(prefix="/loans", tags=["loans"])

_MANAGE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT)
_VIEW = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT, Role.MANAGER, Role.AUDITOR)
_APPROVE = require_roles(Role.ADMIN, Role.PAYROLL_MANAGER, Role.ACCOUNTANT, Role.MANAGER)


def _to_out(db: Session, loan: Loan) -> LoanOut:
    return LoanOut(
        id=loan.id,
        employee_id=loan.employee_id,
        principal_minor=loan.principal_minor,
        interest_rate_bps=loan.interest_rate_bps,
        total_repayable_minor=loan.total_repayable_minor,
        num_installments=loan.num_installments,
        installment_minor=loan.installment_minor,
        start_date=loan.start_date,
        status=loan.status,
        outstanding_minor=outstanding_loan_balance(db, loan),
        created_at=loan.created_at,
    )


def _get_loan_or_404(db: Session, loan_id: uuid.UUID) -> Loan:
    loan = db.get(Loan, loan_id)
    if loan is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="loan not found")
    return loan


@router.post("/me", response_model=LoanOut, status_code=status.HTTP_201_CREATED)
def request_my_loan(
    body: LoanCreate,
    db: Session = Depends(get_tenant_db),
    employee: Employee = Depends(get_current_employee),
    claims: TokenClaims = Depends(get_current_claims),
) -> LoanOut:
    try:
        loan = request_loan(
            db,
            org_id=employee.org_id,
            employee=employee,
            principal_minor=body.principal_minor,
            num_installments=body.num_installments,
            start_date=body.start_date,
            interest_rate_bps=body.interest_rate_bps,
            requires_approval=True,
        )
    except (ActiveLoanExistsError, LoanEligibilityError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    get_or_create_instance(
        db,
        org_id=employee.org_id,
        request_type=ApprovalRequestType.LOAN,
        request_id=loan.id,
        requester_employee_id=employee.id,
    )
    record_audit_event(
        db,
        org_id=employee.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="loan.request",
        entity_type="loan",
        entity_id=loan.id,
        metadata={"principal_minor": loan.principal_minor},
    )
    return _to_out(db, loan)


@router.get("/me", response_model=list[LoanOut])
def list_my_loans(
    db: Session = Depends(get_tenant_db), employee: Employee = Depends(get_current_employee)
) -> list[LoanOut]:
    loans = db.scalars(select(Loan).where(Loan.employee_id == employee.id))
    return [_to_out(db, loan) for loan in loans]


@router.get("", response_model=list[LoanOut])
def list_loans(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_VIEW)
) -> list[LoanOut]:
    query = select(Loan)
    if claims.role == Role.MANAGER.value:
        manager = db.scalar(select(Employee).where(Employee.account_id == claims.account_id))
        if manager is None:
            return []
        report_ids = select(Employee.id).where(Employee.manager_id == manager.id)
        query = query.where(Loan.employee_id.in_(report_ids))
    loans = db.scalars(query.order_by(Loan.created_at.desc()))
    return [_to_out(db, loan) for loan in loans]


@router.get("/{loan_id}", response_model=LoanOut)
def get_loan(
    loan_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_VIEW),
) -> LoanOut:
    loan = _get_loan_or_404(db, loan_id)
    if claims.role == Role.MANAGER.value:
        manager = db.scalar(select(Employee).where(Employee.account_id == claims.account_id))
        if manager is None or loan.employee_id not in set(
            db.scalars(select(Employee.id).where(Employee.manager_id == manager.id))
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="loan not found")
    return _to_out(db, loan)


@router.post("/{loan_id}/cancel", response_model=LoanOut)
def cancel_loan_endpoint(
    loan_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> LoanOut:
    loan = _get_loan_or_404(db, loan_id)
    try:
        cancel_loan(db, loan)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="loan.cancel",
        entity_type="loan",
        entity_id=loan.id,
    )
    return _to_out(db, loan)


@router.post("/{loan_id}/approve", response_model=LoanOut)
def approve_loan_endpoint(
    loan_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_APPROVE),
) -> LoanOut:
    loan = _get_loan_or_404(db, loan_id)
    if loan.status != LoanStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="loan is not pending approval"
        )
    try:
        instance, is_final = decide(
            db,
            claims=claims,
            request_type=ApprovalRequestType.LOAN,
            request_id=loan.id,
            requester_employee_id=loan.employee_id,
            approve=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if is_final:
        loan.status = LoanStatus.ACTIVE
        db.add(loan)
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="loan.approve",
        entity_type="loan",
        entity_id=loan.id,
        metadata={"approval_status": instance.status.value},
    )
    return _to_out(db, loan)


@router.post("/{loan_id}/disburse", response_model=LoanOut)
def disburse_loan_endpoint(
    loan_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> LoanOut:
    loan = _get_loan_or_404(db, loan_id)
    try:
        disburse_loan(db, loan, actor_account_id=claims.account_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="loan.disburse",
        entity_type="loan",
        entity_id=loan.id,
        metadata={"principal_minor": loan.principal_minor},
    )
    return _to_out(db, loan)


@router.post("/{loan_id}/reject", response_model=LoanOut)
def reject_loan_endpoint(
    loan_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_APPROVE),
) -> LoanOut:
    loan = _get_loan_or_404(db, loan_id)
    if loan.status != LoanStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="loan is not pending approval"
        )
    try:
        instance, _ = decide(
            db,
            claims=claims,
            request_type=ApprovalRequestType.LOAN,
            request_id=loan.id,
            requester_employee_id=loan.employee_id,
            approve=False,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    loan.status = LoanStatus.REJECTED
    db.add(loan)
    db.flush()
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="loan.reject",
        entity_type="loan",
        entity_id=loan.id,
        metadata={"approval_status": instance.status.value},
    )
    return _to_out(db, loan)
