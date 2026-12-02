import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class PayrollReconciliationExceptionResolve(BaseModel):
    resolution_note: str = Field(min_length=5, max_length=1000)


class PayrollReconciliationExceptionOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    bank_account_id: uuid.UUID
    statement_line_id: uuid.UUID
    exception_type: str
    description: str
    amount_minor: int
    status: str
    resolution_note: str | None
    resolved_by: uuid.UUID | None
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class PayrollReconciliationExceptionSummaryOut(BaseModel):
    total_count: int
    open_count: int
    resolved_count: int
    open_exposure_minor: int
    resolved_amount_minor: int
    exception_type_counts: dict[str, int]
    payroll_statement_line_count: int
    unmatched_statement_line_count: int
    allocation_count: int
    allocated_minor: int
    unallocated_minor: int
    partial_settlement_count: int
    overallocated_exception_count: int
