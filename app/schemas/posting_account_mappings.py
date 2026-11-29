import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class PostingAccountMappingUpdate(BaseModel):
    chart_account_id: uuid.UUID


class PostingAccountMappingOut(BaseModel):
    role: str
    chart_account_id: uuid.UUID
    account_code: str
    account_number: str
    account_name: str
    account_type: str
    updated_at: datetime

