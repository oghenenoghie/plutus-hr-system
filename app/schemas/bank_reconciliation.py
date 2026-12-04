import uuid
from datetime import date, datetime

from pydantic import BaseModel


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


class LedgerReconciliationAccountHistoryOut(BaseModel):
    account_code: str
    line_count: int
    matched_count: int
    unmatched_count: int
    unmatched_amount_minor: int
    first_transaction_date: date
    last_transaction_date: date

    model_config = {"from_attributes": True}


class LedgerReconciliationHistoryOut(BaseModel):
    """The frozen ledger-account reconciliation: always read-only. accounts
    lists every account code with recorded lines, so the UI can show what
    still needs entering in the bank-account reconciliation."""

    frozen: bool = True
    notice: str
    accounts: list[LedgerReconciliationAccountHistoryOut]
