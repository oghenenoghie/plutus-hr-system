"""Private vendor-bill attachments stored through the shared object-storage adapter."""

import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.storage import bill_attachment_object_key, get_object_storage
from app.models.bill import Bill
from app.models.bill_attachment import BillAttachment

MAX_BILL_ATTACHMENT_BYTES = 10 * 1024 * 1024
BILL_ATTACHMENT_URL_TTL_SECONDS = 15 * 60
ALLOWED_BILL_ATTACHMENT_TYPES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/heic",
    "image/heif",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class InvalidBillAttachmentError(ValueError):
    pass


def _safe_file_name(value: str | None) -> str:
    name = (value or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip(".-")
    return name[-120:] or "attachment"


def upload_bill_attachment(
    db: Session,
    *,
    bill: Bill,
    uploaded_by: uuid.UUID | None,
    title: str,
    file_name: str | None,
    content_type: str | None,
    data: bytes,
) -> BillAttachment:
    title = title.strip()
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    if not title:
        raise InvalidBillAttachmentError("an attachment needs a title")
    if not data:
        raise InvalidBillAttachmentError("the file is empty")
    if len(data) > MAX_BILL_ATTACHMENT_BYTES:
        raise InvalidBillAttachmentError("bill attachments can be up to 10 MB")
    if kind not in ALLOWED_BILL_ATTACHMENT_TYPES:
        raise InvalidBillAttachmentError("attachments must be PDFs, photos or Word documents")

    attachment_id = uuid.uuid4()
    safe_name = _safe_file_name(file_name)
    key = bill_attachment_object_key(bill.org_id, bill.id, attachment_id, safe_name)
    get_object_storage().put_object(key, data, content_type=kind)
    attachment = BillAttachment(
        id=attachment_id,
        org_id=bill.org_id,
        bill_id=bill.id,
        uploaded_by=uploaded_by,
        title=title,
        storage_key=key,
        file_name=safe_name,
        content_type=kind,
        size_bytes=len(data),
    )
    db.add(attachment)
    db.flush()
    return attachment


def bill_attachment_url(attachment: BillAttachment, *, base_url: str) -> str:
    return get_object_storage().presigned_url(
        attachment.storage_key,
        ttl_seconds=BILL_ATTACHMENT_URL_TTL_SECONDS,
        base_url=base_url,
    )


def list_bill_attachments(
    db: Session, *, org_id: uuid.UUID, bill_id: uuid.UUID
) -> list[BillAttachment]:
    return list(
        db.scalars(
            select(BillAttachment)
            .where(BillAttachment.org_id == org_id, BillAttachment.bill_id == bill_id)
            .order_by(BillAttachment.created_at, BillAttachment.id)
        )
    )
