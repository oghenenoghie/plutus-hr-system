import uuid
from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import get_current_claims, get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.accounting.posting_rules import PostingLine
from app.domain.permissions import Permission
from app.models.approval import ApprovalRequestType
from app.models.journal_entry import JournalSourceType
from app.models.manual_journal_draft import ManualJournalDraft
from app.schemas.approvals import DecisionBody
from app.schemas.general_ledger import (
    AccountLedgerOut,
    JournalEntryOut,
    JournalReversalCreate,
    LedgerEntryOut,
    TrialBalanceLine,
    TrialBalanceReport,
)
from app.schemas.manual_journals import ManualJournalDraftOut, ManualJournalSubmit
from app.services import approvals
from app.services.audit import record_audit_event
from app.services.general_ledger import (
    JournalReversalRefused,
    account_ledger,
    get_journal,
    list_ledger_entries,
    reverse_manual_journal,
    trial_balance,
    trial_balance_report,
)
from app.services.posting import post_journal

router = APIRouter(prefix="/general-ledger", tags=["accounting"])
_MANAGE = require_permission(Permission.ACCOUNTING_MANAGE)


@router.get("/entries", response_model=list[LedgerEntryOut])
def get_ledger_entries(
    account: str | None = None,
    pay_run_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[LedgerEntryOut]:
    return list_ledger_entries(
        db,
        org_id=claims.org_id,
        account=account,
        pay_run_id=pay_run_id,
        department_id=department_id,
        from_date=from_date,
        to_date=to_date,
    )


@router.get("/accounts/{account_code}/ledger", response_model=AccountLedgerOut)
def get_account_ledger(
    account_code: str,
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = 500,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> AccountLedgerOut:
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(status_code=400, detail="from_date cannot be after to_date")
    try:
        return account_ledger(
            db,
            org_id=claims.org_id,
            account_code=account_code,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
        )
    except ValueError as exc:
        code = 404 if str(exc) == "account not found" else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.get("/trial-balance", response_model=list[TrialBalanceLine])
def get_trial_balance(
    as_of: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[TrialBalanceLine]:
    return trial_balance(db, org_id=claims.org_id, as_of=as_of)


@router.get("/trial-balance/report", response_model=TrialBalanceReport)
def get_trial_balance_report(
    as_of: date | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> TrialBalanceReport:
    return trial_balance_report(db, org_id=claims.org_id, as_of=as_of)


@router.get("/journals/{journal_entry_id}", response_model=JournalEntryOut)
def read_journal(
    journal_entry_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> JournalEntryOut:
    try:
        return get_journal(db, org_id=claims.org_id, journal_entry_id=journal_entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/journal-drafts",
    response_model=ManualJournalDraftOut,
    status_code=status.HTTP_201_CREATED,
)
def submit_manual_journal(
    body: ManualJournalSubmit,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> ManualJournalDraft:
    if len(body.lines) < 2:
        raise HTTPException(status_code=400, detail="a journal entry needs at least two lines")
    debit = sum(line.debit_minor for line in body.lines)
    credit = sum(line.credit_minor for line in body.lines)
    if debit <= 0 or debit != credit:
        raise HTTPException(
            status_code=400,
            detail="journal debits and credits must be equal and greater than zero",
        )
    for line in body.lines:
        if (
            line.debit_minor < 0
            or line.credit_minor < 0
            or ((line.debit_minor > 0) == (line.credit_minor > 0))
        ):
            raise HTTPException(
                status_code=400,
                detail="each line must contain exactly one positive debit or credit",
            )
    draft = ManualJournalDraft(
        org_id=claims.org_id,
        created_by_account_id=claims.account_id,
        entry_date=body.entry_date,
        description=body.description.strip(),
        lines=[line.model_dump() for line in body.lines],
        status="pending",
    )
    db.add(draft)
    db.flush()
    approvals.get_or_create_instance(
        db,
        org_id=claims.org_id,
        request_type=ApprovalRequestType.MANUAL_JOURNAL,
        request_id=draft.id,
        requester_employee_id=None,
        requester_account_id=claims.account_id,
    )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="manual_journal.submit",
        entity_type="manual_journal_draft",
        entity_id=draft.id,
        metadata={"line_count": len(body.lines), "entry_date": body.entry_date.isoformat()},
    )
    return draft


@router.get("/journal-drafts", response_model=list[ManualJournalDraftOut])
def list_manual_journal_drafts(
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[ManualJournalDraft]:
    return list(
        db.scalars(
            select(ManualJournalDraft)
            .where(ManualJournalDraft.org_id == claims.org_id)
            .order_by(ManualJournalDraft.created_at.desc())
        )
    )


def _decide_manual_journal(
    draft_id: uuid.UUID,
    approve: bool,
    body: DecisionBody,
    db: Session,
    claims: TokenClaims,
) -> ManualJournalDraft:
    draft = db.scalar(
        select(ManualJournalDraft)
        .where(
            ManualJournalDraft.id == draft_id,
            ManualJournalDraft.org_id == claims.org_id,
        )
        .with_for_update()
    )
    if draft is None:
        raise HTTPException(status_code=404, detail="manual journal not found")
    if draft.status != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"manual journal is {draft.status}, not pending",
        )
    try:
        instance, is_final = approvals.decide(
            db,
            claims=claims,
            request_type=ApprovalRequestType.MANUAL_JOURNAL,
            request_id=draft.id,
            requester_employee_id=None,
            requester_account_id=draft.created_by_account_id,
            approve=approve,
            comment=body.comment,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if is_final and not approve:
        draft.status = "rejected"
        draft.decided_at = datetime.now(UTC)
    elif is_final:
        try:
            lines = [
                PostingLine(
                    account=line["account_code"],
                    debit_minor=line["debit_minor"],
                    credit_minor=line["credit_minor"],
                    description=line.get("description"),
                )
                for line in draft.lines
            ]
            journal = post_journal(
                db,
                org_id=claims.org_id,
                entry_date=draft.entry_date,
                source_type=JournalSourceType.MANUAL_JOURNAL,
                source_id=draft.id,
                source_event="manual_journal.approved",
                description=draft.description,
                lines=lines,
                actor_account_id=claims.account_id,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        draft.status = "posted"
        draft.posted_journal_entry_id = journal.id
        draft.decided_at = datetime.now(UTC)

    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="manual_journal.approve" if approve else "manual_journal.reject",
        entity_type="manual_journal_draft",
        entity_id=draft.id,
        metadata={"final_step": is_final, "approval_instance_id": str(instance.id)},
    )
    db.flush()
    return draft


@router.post("/journal-drafts/{draft_id}/approve", response_model=ManualJournalDraftOut)
def approve_manual_journal(
    draft_id: uuid.UUID,
    body: DecisionBody | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(get_current_claims),
) -> ManualJournalDraft:
    return _decide_manual_journal(draft_id, True, body or DecisionBody(), db, claims)


@router.post("/journal-drafts/{draft_id}/reject", response_model=ManualJournalDraftOut)
def reject_manual_journal(
    draft_id: uuid.UUID,
    body: DecisionBody | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(get_current_claims),
) -> ManualJournalDraft:
    return _decide_manual_journal(draft_id, False, body or DecisionBody(), db, claims)


@router.post("/journal-entries", status_code=status.HTTP_409_CONFLICT)
def create_journal_entry_legacy() -> None:
    raise HTTPException(
        status_code=409,
        detail="direct journal posting is disabled; submit to /general-ledger/journal-drafts for approval",
    )


@router.post("/journal-entries/{journal_entry_id}/reverse", response_model=JournalEntryOut)
def reverse_journal_entry(
    journal_entry_id: uuid.UUID,
    body: JournalReversalCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> JournalEntryOut:
    """Reverse an approved manual journal. Journals posted by a document
    (bill, invoice, pay run, ...) are refused with where to correct them,
    so the document and the ledger never disagree."""
    try:
        reversal = reverse_manual_journal(
            db,
            org_id=claims.org_id,
            journal_entry_id=journal_entry_id,
            reason=body.reason,
            reversal_date=body.reversal_date,
            actor_account_id=claims.account_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except JournalReversalRefused as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="journal.reverse",
        entity_type="journal_entry",
        entity_id=journal_entry_id,
        metadata={
            "reversal_journal_id": str(reversal.id),
            "reversal_date": reversal.entry_date.isoformat(),
            "reason": body.reason.strip(),
        },
    )
    return get_journal(db, org_id=claims.org_id, journal_entry_id=reversal.id)
