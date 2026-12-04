import uuid
from datetime import date, datetime

from pydantic import BaseModel


class PayrollOperationalReportLineOut(BaseModel):
    statement_line_id: uuid.UUID
    statement_date: date
    description: str
    statement_amount_minor: int
    allocated_minor: int
    unallocated_minor: int
    settlement_status: str
    open_exception_count: int


class PayrollOperationalReportSessionOut(BaseModel):
    id: uuid.UUID
    statement_start_date: date
    statement_end_date: date
    status: str
    opening_balance_minor: int
    closing_balance_minor: int
    completed_at: datetime | None


class PayrollOperationalReportOut(BaseModel):
    bank_account_id: uuid.UUID
    generated_at: datetime
    start_date: date
    end_date: date
    statement_line_count: int
    fully_settled_line_count: int
    partially_settled_line_count: int
    unmatched_line_count: int
    statement_amount_minor: int
    allocated_minor: int
    unallocated_minor: int
    open_exception_count: int
    open_exception_amount_minor: int
    resolved_exception_count: int
    resolved_exception_amount_minor: int
    open_session_count: int
    completed_session_count: int
    lines: list[PayrollOperationalReportLineOut]
    sessions: list[PayrollOperationalReportSessionOut]
