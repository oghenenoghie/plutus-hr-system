import uuid

import httpx
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_claims, get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.models.approval import ApprovalRequestType
from app.models.bill import Bill, BillPayment
from app.models.organisation import Organisation
from app.models.vendor import Vendor
from app.schemas.bill_attachments import BillAttachmentOut
from app.schemas.bills import (
    BillCreate,
    BillOut,
    BillPaymentCreate,
    BillPaymentOut,
    BillPaymentReverse,
    EmailBillRequest,
)
from app.schemas.invoices import VatOptionsOut
from app.services import approvals
from app.services.audit import record_audit_event
from app.services.bill_attachments import (
    MAX_BILL_ATTACHMENT_BYTES,
    InvalidBillAttachmentError,
    bill_attachment_url,
    list_bill_attachments,
    upload_bill_attachment,
)
from app.services.bill_pdf import render_bill_pdf
from app.services.bills import (
    approve_bill,
    pay_bill,
    register_bill,
    reverse_bill_payment,
    void_bill,
)
from app.services.document_email import email_bill_pdf
from app.services.jurisdiction import rules_for_organisation
from app.services.vat_options import vat_options

router = APIRouter(prefix="/bills", tags=["accounting"])

_MANAGE = require_permission(Permission.ACCOUNTING_PAYABLES_MANAGE)


def _get_bill_or_404(db: Session, bill_id: uuid.UUID) -> Bill:
    bill = db.get(Bill, bill_id)
    if bill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bill not found")
    return bill


def _get_bill_vendor_org(db: Session, bill_id: uuid.UUID) -> tuple[Bill, Vendor, Organisation]:
    bill = _get_bill_or_404(db, bill_id)
    vendor = db.get(Vendor, bill.vendor_id)
    organisation = db.get(Organisation, bill.org_id)
    if vendor is None or organisation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bill not found")
    return bill, vendor, organisation


@router.get("/vat-options", response_model=VatOptionsOut)
def get_vat_options(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_MANAGE)
) -> VatOptionsOut:
    """What the bill form's VAT dropdown offers: the same choices as an
    invoice's, for the VAT the vendor charged."""
    return vat_options(db, claims.org_id)


@router.post("", response_model=BillOut, status_code=status.HTTP_201_CREATED)
def create_bill(
    body: BillCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Bill:
    try:
        bill = register_bill(db, org_id=claims.org_id, **body.model_dump())
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="a bill with this number already exists for this vendor",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    approvals.get_or_create_instance(
        db,
        org_id=claims.org_id,
        request_type=ApprovalRequestType.BILL,
        request_id=bill.id,
        requester_employee_id=None,
        requester_account_id=claims.account_id,
    )
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bill.create",
        entity_type="bill",
        entity_id=bill.id,
        metadata={
            "bill_number": bill.bill_number,
            "amount_minor": bill.amount_minor,
            "vat_minor": bill.vat_minor,
        },
    )
    return bill


@router.get("", response_model=list[BillOut])
def list_bills(
    db: Session = Depends(get_tenant_db), _claims: TokenClaims = Depends(_MANAGE)
) -> list[Bill]:
    return list(db.scalars(select(Bill).order_by(Bill.bill_date.desc())))


@router.get("/{bill_id}", response_model=BillOut)
def get_bill(
    bill_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> Bill:
    return _get_bill_or_404(db, bill_id)


@router.post("/{bill_id}/approve", response_model=BillOut)
def approve(
    bill_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(get_current_claims),
) -> Bill:
    bill = _get_bill_or_404(db, bill_id)
    rules = (
        rules_for_organisation(db, claims.org_id, bill.bill_date)
        if bill.wht_category is not None
        else None
    )
    try:
        _, is_final = approvals.decide(
            db,
            claims=claims,
            request_type=ApprovalRequestType.BILL,
            request_id=bill.id,
            requester_employee_id=None,
            approve=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not is_final:
        return bill
    try:
        approved = approve_bill(db, bill, rules=rules, actor_account_id=claims.account_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bill.approve",
        entity_type="bill",
        entity_id=approved.id,
    )
    return approved


@router.post("/{bill_id}/pay", response_model=BillOut)
def pay(
    bill_id: uuid.UUID,
    body: BillPaymentCreate | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Bill:
    bill = _get_bill_or_404(db, bill_id)
    payment_amount = body.amount_minor if body else bill.outstanding_minor
    try:
        paid = pay_bill(
            db,
            bill,
            amount_minor=payment_amount,
            cash_account_code=body.cash_account_code if body else "cash",
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bill.pay",
        entity_type="bill",
        entity_id=paid.id,
        metadata={"amount_minor": payment_amount},
    )
    return paid


@router.get("/{bill_id}/payments", response_model=list[BillPaymentOut])
def list_bill_payments(
    bill_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> list[BillPayment]:
    bill = _get_bill_or_404(db, bill_id)
    return list(
        db.scalars(
            select(BillPayment)
            .where(BillPayment.bill_id == bill.id)
            .order_by(BillPayment.created_at, BillPayment.id)
        )
    )


@router.post("/{bill_id}/payments/{payment_id}/reverse", response_model=BillOut)
def reverse_payment(
    bill_id: uuid.UUID,
    payment_id: uuid.UUID,
    body: BillPaymentReverse,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Bill:
    bill = _get_bill_or_404(db, bill_id)
    payment = db.scalar(
        select(BillPayment).where(
            BillPayment.id == payment_id,
            BillPayment.bill_id == bill.id,
            BillPayment.org_id == claims.org_id,
        )
    )
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bill payment not found")
    try:
        updated = reverse_bill_payment(
            db, bill, payment, reason=body.reason, actor_account_id=claims.account_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bill.payment.reverse",
        entity_type="bill",
        entity_id=bill.id,
        metadata={"payment_id": str(payment.id), "amount_minor": payment.amount_minor},
    )
    return updated


@router.post("/{bill_id}/void", response_model=BillOut)
def void(
    bill_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Bill:
    bill = _get_bill_or_404(db, bill_id)
    try:
        voided = void_bill(db, bill, actor_account_id=claims.account_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bill.void",
        entity_type="bill",
        entity_id=voided.id,
    )
    return voided


@router.get("/{bill_id}/pdf")
def download_bill_pdf(
    bill_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> Response:
    bill, vendor, organisation = _get_bill_vendor_org(db, bill_id)
    pdf_bytes = render_bill_pdf(organisation=organisation, bill=bill, vendor=vendor)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="bill-{bill.bill_number}.pdf"'},
    )


@router.post("/{bill_id}/email", status_code=status.HTTP_204_NO_CONTENT)
def email_bill(
    bill_id: uuid.UUID,
    body: EmailBillRequest,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> None:
    bill, vendor, organisation = _get_bill_vendor_org(db, bill_id)
    try:
        email_bill_pdf(organisation=organisation, bill=bill, vendor=vendor, to=body.to)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (RuntimeError, httpx.HTTPError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=f"email delivery failed: {exc}"
        ) from exc


@router.post(
    "/{bill_id}/attachments/upload",
    response_model=BillAttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
def upload_attachment(
    bill_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(...),
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> BillAttachmentOut:
    bill = _get_bill_or_404(db, bill_id)
    if bill.org_id != claims.org_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bill not found")
    data = file.file.read(MAX_BILL_ATTACHMENT_BYTES + 1)
    try:
        attachment = upload_bill_attachment(
            db,
            bill=bill,
            uploaded_by=claims.account_id,
            title=title,
            file_name=file.filename,
            content_type=file.content_type,
            data=data,
        )
    except InvalidBillAttachmentError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="bill.attachment.upload",
        entity_type="bill_attachment",
        entity_id=attachment.id,
        metadata={
            "bill_id": str(bill.id),
            "file_name": attachment.file_name,
            "content_type": attachment.content_type,
            "size_bytes": attachment.size_bytes,
        },
    )
    result = BillAttachmentOut.model_validate(attachment)
    result.storage_url = bill_attachment_url(attachment, base_url=str(request.base_url).rstrip("/"))
    return result


@router.get("/{bill_id}/attachments", response_model=list[BillAttachmentOut])
def get_attachments(
    bill_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> list[BillAttachmentOut]:
    bill = _get_bill_or_404(db, bill_id)
    if bill.org_id != claims.org_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="bill not found")
    results = []
    for attachment in list_bill_attachments(db, org_id=claims.org_id, bill_id=bill.id):
        result = BillAttachmentOut.model_validate(attachment)
        result.storage_url = bill_attachment_url(
            attachment, base_url=str(request.base_url).rstrip("/")
        )
        results.append(result)
    return results
