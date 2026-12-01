import uuid
from datetime import datetime

from pydantic import BaseModel


class BillAttachmentOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    bill_id: uuid.UUID
    title: str
    file_name: str
    content_type: str
    size_bytes: int
    uploaded_by: uuid.UUID | None
    created_at: datetime
    storage_url: str | None = None

    model_config = {"from_attributes": True}
