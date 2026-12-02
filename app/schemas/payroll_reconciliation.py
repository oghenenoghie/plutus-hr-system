import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field


class PayrollStatementAllocationCreate(BaseModel):
    payslip_id: uuid.UUID
    allocated_minor: int = Field(gt=0)


class PayrollStatementAllocationOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    statement_line_id: uuid.UUID
    payslip_id: uuid.UUID
    allocated_minor: int
    created_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class PayrollReconciliationLineOut(BaseModel):
    statement_line_id: uuid.UUID
    statement_date: date
    description: str
    statement_amount_minor: int
    allocated_minor: int
    unallocated_minor: int
    allocations: list[PayrollStatementAllocationOut]


class PayrollReconciliationSummaryOut(BaseModel):
    bank_account_id: uuid.UUID
    statement_line_count: int
    payroll_statement_line_count: int
    allocated_minor: int
    unallocated_minor: int
    lines: list[PayrollReconciliationLineOut]


class PayrollAutoMatchResultOut(BaseModel):
    matched: int
    ambiguous: int
    unmatched: int
