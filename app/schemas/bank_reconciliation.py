import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field


class LedgerStatementLineImportRequest(BaseModel):
    transaction_date: date
    description: str = Field(min_length=1, max_length=500)
    amount_minor: int
    external_reference: str | None = Field(default=None, max_length=255)


class ImportLedgerStatementLinesRequest(BaseModel):
    account_code: str = Field(min_length=1, max_length=64)
    lines: list[LedgerStatementLineImportRequest] = Field(min_length=1, max_length=5000)


class MatchLedgerStatementLineRequest(BaseModel):
    ledger_entry_id: uuid.UUID


class AutoMatchResultOut(BaseModel):
    matched: int
    ambiguous: int
    unmatched: int


class LedgerStatementLineOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    account_code: str
    transaction_date: date
    description: str
    amount_minor: int
    external_reference: str | None
    matched_ledger_entry_id: uuid.UUID | None
    matched_at: datetime | None
    matched_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class LedgerReconciliationLedgerEntryOut(BaseModel):
    """Compact ledger row used to review a possible bank-statement match."""

    id: uuid.UUID
    account: str
    debit_minor: int
    credit_minor: int
    description: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class LedgerReconciliationStatusOut(BaseModel):
    unmatched_statement_lines: list[LedgerStatementLineOut]
    unmatched_ledger_entries: list[LedgerReconciliationLedgerEntryOut]

    model_config = {"from_attributes": True}
