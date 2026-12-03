import uuid
from datetime import date, datetime

from pydantic import BaseModel

from app.schemas.general_ledger import LedgerEntryOut


class CompanyBankAccountCreate(BaseModel):
    bank_name: str
    account_number: str
    account_name: str
    chart_account_code: str


class CompanyBankAccountOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    bank_name: str
    account_number: str
    account_name: str
    chart_account_code: str
    created_at: datetime

    model_config = {"from_attributes": True}


class BankOpeningBalanceCreate(BaseModel):
    amount_minor: int
    opening_date: date


class BankStatementLineCreate(BaseModel):
    statement_date: date
    description: str
    amount_minor: int


class BankStatementLineOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    bank_account_id: uuid.UUID
    statement_date: date
    description: str
    amount_minor: int
    is_payroll: bool = False
    matched_ledger_entry_id: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class BankStatementLineMatch(BaseModel):
    ledger_entry_id: uuid.UUID


class ReconciliationSummaryOut(BaseModel):
    bank_account_id: uuid.UUID
    bank_balance_minor: int
    ledger_balance_minor: int
    difference_minor: int
    unmatched_statement_lines: list[BankStatementLineOut]
    unmatched_ledger_entries: list[LedgerEntryOut]


class BankStatementImportResult(BaseModel):
    imported: int
    duplicates: int
    lines: list[BankStatementLineOut]


class BankReconciliationSessionCreate(BaseModel):
    statement_start_date: date
    statement_end_date: date
    opening_balance_minor: int
    closing_balance_minor: int


class BankReconciliationSessionOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    bank_account_id: uuid.UUID
    statement_start_date: date
    statement_end_date: date
    opening_balance_minor: int
    closing_balance_minor: int
    status: str
    completed_at: datetime | None
    completed_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class BankReconciliationAdjustmentCreate(BaseModel):
    statement_date: date
    amount_minor: int
    offset_account_code: str
    reason: str


class BankReconciliationAdjustmentOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    session_id: uuid.UUID
    bank_account_id: uuid.UUID
    journal_entry_id: uuid.UUID
    statement_date: date
    amount_minor: int
    offset_account_code: str
    reason: str
    created_by: uuid.UUID | None
    created_at: datetime
    reversed: bool = False

    model_config = {"from_attributes": True}


class BankReconciliationAdjustmentReverse(BaseModel):
    reversal_date: date
    reason: str


class BankReconciliationAdjustmentReversalOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    adjustment_id: uuid.UUID
    reversal_journal_entry_id: uuid.UUID
    reversal_reason: str
    created_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}
