import uuid
from typing import Any
from datetime import date, datetime

from pydantic import BaseModel, Field

from app.schemas.general_ledger import JournalEntryLineCreate


class ManualJournalSubmit(BaseModel):
    entry_date: date
    description: str = Field(min_length=1, max_length=500)
    lines: list[JournalEntryLineCreate] = Field(min_length=2)


class ManualJournalDraftOut(BaseModel):
    id: uuid.UUID
    entry_date: date
    description: str
    lines: list[dict[str, Any]]
    status: str
    posted_journal_entry_id: uuid.UUID | None
    created_at: datetime
    decided_at: datetime | None

    model_config = {"from_attributes": True}
