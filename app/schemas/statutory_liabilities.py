import uuid
from datetime import date, datetime

from pydantic import BaseModel

from app.models.statutory_liability import LiabilityScheme, LiabilityStatus


class StatutoryLiabilityOut(BaseModel):
    id: uuid.UUID
    pay_run_id: uuid.UUID | None
    scheme: LiabilityScheme
    state: str | None
    # A country's own obligation (scheme "country"): its line codes and the
    # payable account its remittance clears.
    line_code: str | None = None
    liability_account: str | None = None
    authority: str
    base_minor: int
    amount_minor: int
    period_start: date
    period_end: date
    due_date: date
    status: LiabilityStatus
    filed_at: datetime | None
    remitted_at: datetime | None
    remittance_reference: str | None
    remittance_journal_id: uuid.UUID | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class RemitRequest(BaseModel):
    reference: str | None = None
    bank_account_id: uuid.UUID | None = None


class AnnualItfRequest(BaseModel):
    year: int
    annual_payroll_minor: int
    qualifies: bool
