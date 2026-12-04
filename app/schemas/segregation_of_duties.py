import uuid
from datetime import date, datetime

from pydantic import BaseModel


class SegregationOfDutiesFinding(BaseModel):
    """One transaction where a single login took two steps that should be
    split between two people."""

    rule: str
    rule_label: str
    entity_type: str
    entity_id: uuid.UUID
    reference: str | None
    account_id: uuid.UUID
    # None when the login is no longer a member of the organisation.
    account_email: str | None
    first_step: str
    first_step_at: datetime
    second_step: str
    second_step_at: datetime


class SegregationOfDutiesCheck(BaseModel):
    rule: str
    label: str
    # Where the two actors come from: "records" (fields on the transaction
    # and its approval decisions), "audit log" (events recorded since audit
    # logging began), or both.
    source: str
    finding_count: int


class SegregationOfDutiesReportOut(BaseModel):
    from_date: date | None
    to_date: date | None
    findings: list[SegregationOfDutiesFinding]
    checks: list[SegregationOfDutiesCheck]
    # What this report can't see, so an empty report isn't over-read.
    not_detectable: list[str]
