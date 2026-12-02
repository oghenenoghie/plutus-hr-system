import uuid
from datetime import date

from pydantic import BaseModel, Field


class PayrollMatchSuggestionOut(BaseModel):
    payslip_id: uuid.UUID
    pay_run_id: uuid.UUID
    employee_name: str
    employee_number: str
    period_start: date
    period_end: date
    net_minor: int
    outstanding_minor: int
    statement_remaining_minor: int
    exact_amount_match: bool
    confidence_score: int = Field(ge=0, le=110)
    evidence: list[str]
