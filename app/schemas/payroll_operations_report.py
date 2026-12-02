import uuid
from datetime import datetime

from pydantic import BaseModel


class PayrollOperationsReportOut(BaseModel):
    bank_account_id: uuid.UUID
    generated_at: datetime
    sessions_total: int
    sessions_open: int
    sessions_completed: int
    payroll_statement_line_count: int
    payroll_debit_minor: int
    allocated_minor: int
    outstanding_minor: int
    open_exception_count: int
    open_exception_exposure_minor: int
    resolved_exception_count: int
    resolved_exception_amount_minor: int
