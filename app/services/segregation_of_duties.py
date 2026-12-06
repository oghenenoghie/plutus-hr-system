"""Segregation-of-duties report (ACCOUNTING_IMPLEMENTATION_AUDIT.md Phase 16,
finding P12).

Lists transactions where one login did two steps that should be split
between two people: entering and approving, approving and paying,
preparing and locking or closing. Read-only: it changes nothing and blocks
nothing.

Each check pairs two steps of the same transaction. A step's actor comes
from the transaction's own records where they say who acted (a pay run's
locked_by and disbursed_by, a reconciliation's completed_by, a manual
journal's maker, every approval decision's decider, the employee who made a
claim) and from the audit log only where they don't (who entered or paid a
bill, who reimbursed a claim, who disbursed a loan, who created a pay run or
started a reconciliation). Audit-log steps exist only for events recorded
since audit logging began, which the report says.

Manual journals can't be approved by their maker today (approvals.decide
refuses it), so that check is expected to come back empty; it is run so
the report shows the control holding, and catches anything older.
"""

import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, func, select
from sqlalchemy.orm import Session

from app.models.account import Account
from app.models.approval import (
    ApprovalDecisionType,
    ApprovalInstance,
    ApprovalInstanceDecision,
    ApprovalRequestType,
)
from app.models.audit_log import AuditLog
from app.models.bank_reconciliation_session import BankReconciliationSession
from app.models.bill import Bill
from app.models.contractor_invoice import ContractorInvoice
from app.models.employee import Employee
from app.models.expense import Expense
from app.models.loan import Loan
from app.models.manual_journal_draft import ManualJournalDraft
from app.models.membership import Membership
from app.models.pay_run import PayRun
from app.schemas.segregation_of_duties import (
    SegregationOfDutiesCheck,
    SegregationOfDutiesFinding,
    SegregationOfDutiesReportOut,
)
from app.services.jurisdiction import organisation_currency
from app.services.report_export import money

# Nigeria is UTC+1 all year; a fixed offset like app/services/posting.py,
# so the Windows desktop build needs no time zone database.
_LAGOS = timezone(timedelta(hours=1))

RECORDS = "records"
AUDIT_LOG = "audit log"

NOT_DETECTABLE = [
    (
        "Steps read from the audit log (entering or paying a bill, reimbursing an expense "
        "claim, disbursing a loan, creating or validating a pay run, starting a bank "
        "reconciliation, entering or paying a contractor invoice) are only seen for events "
        "recorded since audit logging began."
    ),
    (
        "Steps run by a scheduled job, such as a recurring bill being raised, record no "
        "login, so they can't be matched to a person."
    ),
    (
        "Direct expenditures created before maker-checker approval was introduced were "
        "posted in one step and have no separate approval actor to compare."
    ),
    (
        "Customer invoices and receipts, fixed assets, inventory documents and HR requests "
        "such as leave aren't covered by this report."
    ),
]


@dataclass(frozen=True)
class _Window:
    start: datetime | None
    end: datetime | None

    def applies(self, column: Any) -> list[ColumnElement[bool]]:
        clauses: list[ColumnElement[bool]] = []
        if self.start is not None:
            clauses.append(column >= self.start)
        if self.end is not None:
            clauses.append(column < self.end)
        return clauses


def _start_of(day: date) -> datetime:
    """Midnight at the start of `day`, Nigeria time: report dates are Lagos
    calendar days, while timestamps are stored in UTC."""
    return datetime.combine(day, time.min, tzinfo=_LAGOS)


def _window(from_date: date | None, to_date: date | None) -> _Window:
    return _Window(
        start=_start_of(from_date) if from_date is not None else None,
        end=_start_of(to_date + timedelta(days=1)) if to_date is not None else None,
    )


@dataclass(frozen=True)
class _Step:
    """One step of a transaction: `query(org_id)` selects one row per time
    it was taken, as (entity_id, account_id, at) — the transaction, the
    login that took the step, and when."""

    description: str
    source: str
    query: Callable[[uuid.UUID], Select[Any]]


def _field_step(description: str, model: Any, account: Any, at: Any) -> _Step:
    """The actor and time are columns on the transaction itself."""

    def query(org_id: uuid.UUID) -> Select[Any]:
        return select(
            model.id.label("entity_id"), account.label("account_id"), at.label("at")
        ).where(model.org_id == org_id, account.is_not(None), at.is_not(None))

    return _Step(description, RECORDS, query)


def _claimant_step(description: str, model: Any) -> _Step:
    """The employee a claim or loan belongs to, through their linked login.
    Expense and Loan both carry org_id, employee_id and created_at."""

    def query(org_id: uuid.UUID) -> Select[Any]:
        return (
            select(
                model.id.label("entity_id"),
                Employee.account_id.label("account_id"),
                model.created_at.label("at"),
            )
            .join(Employee, Employee.id == model.employee_id)
            .where(model.org_id == org_id, Employee.account_id.is_not(None))
        )

    return _Step(description, RECORDS, query)


def _approval_step(description: str, request_type: ApprovalRequestType) -> _Step:
    """Every approve decision on the request, at any step of its approval
    chain — not just the final one, which is all the audit log records."""

    def query(org_id: uuid.UUID) -> Select[Any]:
        return (
            select(
                ApprovalInstance.request_id.label("entity_id"),
                ApprovalInstanceDecision.decided_by_account_id.label("account_id"),
                ApprovalInstanceDecision.created_at.label("at"),
            )
            .join(
                ApprovalInstance,
                ApprovalInstance.id == ApprovalInstanceDecision.approval_instance_id,
            )
            .where(
                ApprovalInstanceDecision.org_id == org_id,
                ApprovalInstance.request_type == request_type,
                ApprovalInstanceDecision.decision == ApprovalDecisionType.APPROVE,
                ApprovalInstanceDecision.decided_by_account_id.is_not(None),
            )
        )

    return _Step(description, RECORDS, query)


def _audit_step(description: str, entity_type: str, *actions: str) -> _Step:
    """Audit events, where the transaction doesn't record who acted."""

    def query(org_id: uuid.UUID) -> Select[Any]:
        return select(
            AuditLog.entity_id.label("entity_id"),
            AuditLog.account_id.label("account_id"),
            AuditLog.created_at.label("at"),
        ).where(
            AuditLog.org_id == org_id,
            AuditLog.entity_type == entity_type,
            AuditLog.action.in_(actions),
            AuditLog.entity_id.is_not(None),
            AuditLog.account_id.is_not(None),
        )

    return _Step(description, AUDIT_LOG, query)


@dataclass(frozen=True)
class _Check:
    rule: str
    label: str
    entity_type: str
    first: _Step
    second: _Step

    @property
    def source(self) -> str:
        sources = [s for s in (RECORDS, AUDIT_LOG) if s in {self.first.source, self.second.source}]
        return " and ".join(sources)


_bill_approved = _approval_step("approved it", ApprovalRequestType.BILL)
_expense_approved = _approval_step("approved it", ApprovalRequestType.EXPENSE)
_loan_approved = _approval_step("approved it", ApprovalRequestType.LOAN)

CHECKS: list[_Check] = [
    _Check(
        "manual_journal_self_approved",
        "Manual journal approved by the person who submitted it",
        "manual_journal_draft",
        _field_step(
            "submitted the journal",
            ManualJournalDraft,
            ManualJournalDraft.created_by_account_id,
            ManualJournalDraft.created_at,
        ),
        _approval_step("approved it", ApprovalRequestType.MANUAL_JOURNAL),
    ),
    _Check(
        "bill_entered_and_approved",
        "Vendor bill entered and approved by the same person",
        "bill",
        _audit_step("entered the bill", "bill", "bill.create"),
        _bill_approved,
    ),
    _Check(
        "bill_approved_and_paid",
        "Vendor bill approved and paid by the same person",
        "bill",
        _approval_step("approved the bill", ApprovalRequestType.BILL),
        _audit_step("recorded a payment on it", "bill", "bill.pay"),
    ),
    _Check(
        "expense_approved_by_claimant",
        "Expense claim approved by the employee who made it",
        "expense",
        _claimant_step("made the claim", Expense),
        _expense_approved,
    ),
    _Check(
        "expense_approved_and_reimbursed",
        "Expense claim approved and reimbursed by the same person",
        "expense",
        _approval_step("approved the claim", ApprovalRequestType.EXPENSE),
        _audit_step("reimbursed it", "expense", "expense.reimburse"),
    ),
    _Check(
        "loan_approved_by_borrower",
        "Loan approved by the employee who borrowed it",
        "loan",
        _claimant_step("borrowed it", Loan),
        _loan_approved,
    ),
    _Check(
        "loan_approved_and_disbursed",
        "Loan approved and disbursed by the same person",
        "loan",
        _approval_step("approved the loan", ApprovalRequestType.LOAN),
        _audit_step("disbursed it", "loan", "loan.disburse"),
    ),
    _Check(
        "pay_run_prepared_and_locked",
        "Pay run prepared and locked by the same person",
        "pay_run",
        _audit_step("prepared the pay run", "pay_run", "pay_run.create", "pay_run.validate"),
        _field_step("locked it", PayRun, PayRun.locked_by, PayRun.locked_at),
    ),
    _Check(
        "pay_run_locked_and_paid",
        "Pay run locked and marked paid by the same person",
        "pay_run",
        _field_step("locked the pay run", PayRun, PayRun.locked_by, PayRun.locked_at),
        _field_step("marked it paid", PayRun, PayRun.disbursed_by, PayRun.disbursed_at),
    ),
    _Check(
        "bank_reconciliation_prepared_and_closed",
        "Bank reconciliation started and closed by the same person",
        "bank_reconciliation_session",
        _audit_step(
            "started the reconciliation",
            "bank_reconciliation_session",
            "bank_reconciliation.session_created",
        ),
        _field_step(
            "closed it",
            BankReconciliationSession,
            BankReconciliationSession.completed_by,
            BankReconciliationSession.completed_at,
        ),
    ),
    _Check(
        "contractor_invoice_entered_and_paid",
        "Contractor invoice entered and paid by the same person",
        "contractor_invoice",
        _audit_step("entered the invoice", "contractor_invoice", "contractor_invoice.create"),
        _audit_step("paid it", "contractor_invoice", "contractor_invoice.pay"),
    ),
]


@dataclass(frozen=True)
class _Hit:
    entity_id: uuid.UUID
    account_id: uuid.UUID
    first_at: datetime
    second_at: datetime


def _hits(db: Session, org_id: uuid.UUID, check: _Check, window: _Window) -> list[_Hit]:
    """Transactions where the same login took both steps, with the second
    step in the window. Each transaction/login pair is listed once, with
    the earliest time each step was taken (the second step's earliest time
    within the window)."""
    first = check.first.query(org_id).subquery()
    second = check.second.query(org_id).subquery()
    rows = db.execute(
        select(
            second.c.entity_id,
            second.c.account_id,
            func.min(first.c.at),
            func.min(second.c.at),
        )
        .select_from(second)
        .join(
            first,
            and_(
                first.c.entity_id == second.c.entity_id,
                first.c.account_id == second.c.account_id,
            ),
        )
        .where(*window.applies(second.c.at))
        .group_by(second.c.entity_id, second.c.account_id)
    ).all()
    return [_Hit(*row) for row in rows]


def _rows(db: Session, statement: Select[Any]) -> dict[uuid.UUID, str]:
    """{id: reference} from a select of (id, reference)."""
    return {entity_id: reference for entity_id, reference in db.execute(statement)}


def _references(
    db: Session, entity_type: str, ids: list[uuid.UUID], currency: str
) -> dict[uuid.UUID, str]:
    """A human reference per transaction: a bill or invoice number, a pay
    period, a claimant and amount (in the organisation's currency)."""
    if entity_type == "manual_journal_draft":
        return _rows(
            db,
            select(ManualJournalDraft.id, ManualJournalDraft.description).where(
                ManualJournalDraft.id.in_(ids)
            ),
        )
    if entity_type == "bill":
        return _rows(db, select(Bill.id, Bill.bill_number).where(Bill.id.in_(ids)))
    if entity_type == "contractor_invoice":
        return _rows(
            db,
            select(ContractorInvoice.id, ContractorInvoice.invoice_number).where(
                ContractorInvoice.id.in_(ids)
            ),
        )
    if entity_type == "expense":
        return {
            expense_id: f"{name}: {description} ({money(amount, currency)})"
            for expense_id, name, description, amount in db.execute(
                select(Expense.id, Employee.full_name, Expense.description, Expense.amount_minor)
                .join(Employee, Employee.id == Expense.employee_id)
                .where(Expense.id.in_(ids))
            )
        }
    if entity_type == "loan":
        return {
            loan_id: f"{name}: loan of {money(principal, currency)}"
            for loan_id, name, principal in db.execute(
                select(Loan.id, Employee.full_name, Loan.principal_minor)
                .join(Employee, Employee.id == Loan.employee_id)
                .where(Loan.id.in_(ids))
            )
        }
    if entity_type == "pay_run":
        return {
            run_id: f"Pay run {start.isoformat()} to {end.isoformat()}"
            for run_id, start, end in db.execute(
                select(PayRun.id, PayRun.period_start, PayRun.period_end).where(PayRun.id.in_(ids))
            )
        }
    if entity_type == "bank_reconciliation_session":
        return {
            session_id: f"Statement {start.isoformat()} to {end.isoformat()}"
            for session_id, start, end in db.execute(
                select(
                    BankReconciliationSession.id,
                    BankReconciliationSession.statement_start_date,
                    BankReconciliationSession.statement_end_date,
                ).where(BankReconciliationSession.id.in_(ids))
            )
        }
    return {}


def _emails(
    db: Session, org_id: uuid.UUID, account_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str]:
    ids = set(account_ids)
    if not ids:
        return {}
    # Only logins that are members of this organisation.
    rows = db.execute(
        select(Account.id, Account.email)
        .join(Membership, Membership.account_id == Account.id)
        .where(Membership.org_id == org_id, Account.id.in_(ids))
    )
    return {account_id: email for account_id, email in rows}


def segregation_of_duties_report(
    db: Session,
    *,
    org_id: uuid.UUID,
    from_date: date | None = None,
    to_date: date | None = None,
) -> SegregationOfDutiesReportOut:
    """Every finding whose second step falls in the range (Nigeria calendar
    days, inclusive; all time when a bound is omitted), newest first."""
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ValueError("from_date cannot be after to_date")
    window = _window(from_date, to_date)
    found = [(check, hit) for check in CHECKS for hit in _hits(db, org_id, check, window)]

    ids_by_type: dict[str, list[uuid.UUID]] = {}
    for check, hit in found:
        ids_by_type.setdefault(check.entity_type, []).append(hit.entity_id)
    currency = organisation_currency(db, org_id) if ids_by_type else ""
    references = {
        entity_type: _references(db, entity_type, ids, currency)
        for entity_type, ids in ids_by_type.items()
    }
    emails = _emails(db, org_id, (hit.account_id for _, hit in found))

    findings = [
        SegregationOfDutiesFinding(
            rule=check.rule,
            rule_label=check.label,
            entity_type=check.entity_type,
            entity_id=hit.entity_id,
            reference=references[check.entity_type].get(hit.entity_id),
            account_id=hit.account_id,
            account_email=emails.get(hit.account_id),
            first_step=check.first.description,
            first_step_at=hit.first_at,
            second_step=check.second.description,
            second_step_at=hit.second_at,
        )
        for check, hit in found
    ]
    findings.sort(key=lambda f: (f.rule, str(f.entity_id)))
    findings.sort(key=lambda f: f.second_step_at, reverse=True)

    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.rule] = counts.get(finding.rule, 0) + 1
    return SegregationOfDutiesReportOut(
        from_date=from_date,
        to_date=to_date,
        findings=findings,
        checks=[
            SegregationOfDutiesCheck(
                rule=check.rule,
                label=check.label,
                source=check.source,
                finding_count=counts.get(check.rule, 0),
            )
            for check in CHECKS
        ],
        not_detectable=NOT_DETECTABLE,
    )
