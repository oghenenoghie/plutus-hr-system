"""The old ledger-account bank reconciliation, frozen (audit Phase 8, A16).

Its write routes stay so existing clients get a clear answer: 410 Gone,
pointing to the company-bank-account reconciliation. Its read routes keep the
recorded lines visible as history. See app/services/ledger_reconciliation.py.
"""

import uuid
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.models.ledger_statement_line import LedgerStatementLine
from app.schemas.bank_reconciliation import (
    LedgerReconciliationAccountHistoryOut,
    LedgerReconciliationHistoryOut,
    LedgerReconciliationStatusOut,
    LedgerStatementLineOut,
)
from app.services.ledger_reconciliation import (
    FROZEN_MESSAGE,
    history_summary,
    list_statement_lines,
    reconciliation_status,
)

router = APIRouter(prefix="/bank-reconciliation", tags=["bank-reconciliation"])

_MANAGE = require_permission(Permission.ACCOUNTING_BANKING_MANAGE)

_FROZEN_RESPONSES: dict[int | str, dict[str, object]] = {
    status.HTTP_410_GONE: {
        "description": "Ledger-account reconciliation is read-only; use the "
        "company-bank-account reconciliation."
    }
}


def _frozen() -> NoReturn:
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=FROZEN_MESSAGE)


@router.post("/statement-lines", deprecated=True, response_model=None, responses=_FROZEN_RESPONSES)
def create_statement_lines(_claims: TokenClaims = Depends(_MANAGE)) -> NoReturn:
    _frozen()


@router.post("/auto-match", deprecated=True, response_model=None, responses=_FROZEN_RESPONSES)
def auto_match(_claims: TokenClaims = Depends(_MANAGE)) -> NoReturn:
    _frozen()


@router.post(
    "/statement-lines/{line_id}/match",
    deprecated=True,
    response_model=None,
    responses=_FROZEN_RESPONSES,
)
def match_line(line_id: uuid.UUID, _claims: TokenClaims = Depends(_MANAGE)) -> NoReturn:
    _frozen()


@router.post(
    "/statement-lines/{line_id}/unmatch",
    deprecated=True,
    response_model=None,
    responses=_FROZEN_RESPONSES,
)
def unmatch_line(line_id: uuid.UUID, _claims: TokenClaims = Depends(_MANAGE)) -> NoReturn:
    _frozen()


@router.get("/history", response_model=LedgerReconciliationHistoryOut)
def get_history(
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> LedgerReconciliationHistoryOut:
    return LedgerReconciliationHistoryOut(
        notice=FROZEN_MESSAGE,
        accounts=[
            LedgerReconciliationAccountHistoryOut.model_validate(row)
            for row in history_summary(db, claims.org_id)
        ],
    )


@router.get("/statement-lines", response_model=list[LedgerStatementLineOut])
def get_statement_lines(
    account_code: str | None = None,
    unmatched_only: bool = False,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[LedgerStatementLine]:
    return list_statement_lines(
        db, claims.org_id, account_code=account_code, unmatched_only=unmatched_only
    )


@router.get("/status", response_model=LedgerReconciliationStatusOut)
def get_reconciliation_status(
    account_code: str,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> LedgerReconciliationStatusOut:
    result = reconciliation_status(db, claims.org_id, account_code)
    return LedgerReconciliationStatusOut.model_validate(result)
