import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_tenant_db, require_permission
from app.core.security import TokenClaims
from app.domain.permissions import Permission
from app.models.customer import Customer
from app.models.invoice import Invoice
from app.models.organisation import Organisation
from app.schemas.invoices import (
    EmailInvoiceRequest,
    InvoiceCreate,
    InvoiceOut,
    InvoicePaymentRequest,
    InvoiceReceiptRequest,
    InvoiceReceiptReversalRequest,
    NextInvoiceNumberOut,
    VatOptionsOut,
)
from app.services.audit import record_audit_event
from app.services.customer_invoice_payments import (
    invoice_balance,
    invoice_receipts,
    record_invoice_receipt,
    reverse_invoice_receipt,
)
from app.services.document_email import email_invoice_pdf
from app.services.invoice_pdf import render_invoice_pdf
from app.services.invoices import (
    next_invoice_number,
    record_invoice_payment,
    register_invoice,
    send_invoice,
    void_invoice,
)
from app.services.vat_options import vat_options

router = APIRouter(prefix="/invoices", tags=["accounting"])

_MANAGE = require_permission(Permission.ACCOUNTING_MANAGE)


def _get_invoice_or_404(db: Session, invoice_id: uuid.UUID) -> Invoice:
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invoice not found")
    return invoice


def _get_invoice_customer_org(
    db: Session, invoice_id: uuid.UUID
) -> tuple[Invoice, Customer, Organisation]:
    invoice = _get_invoice_or_404(db, invoice_id)
    customer = db.get(Customer, invoice.customer_id)
    organisation = db.get(Organisation, invoice.org_id)
    if customer is None or organisation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invoice not found")
    return invoice, customer, organisation


@router.post("", response_model=InvoiceOut, status_code=status.HTTP_201_CREATED)
def create_invoice(
    body: InvoiceCreate,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Invoice:
    try:
        invoice = register_invoice(db, org_id=claims.org_id, **body.model_dump())
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="an invoice with this number already exists",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="invoice.create",
        entity_type="invoice",
        entity_id=invoice.id,
        metadata={
            "invoice_number": invoice.invoice_number,
            "amount_minor": invoice.amount_minor,
            "vat_minor": invoice.vat_minor,
            "vat_rate_ppm": invoice.vat_rate_ppm,
        },
    )
    return invoice


@router.get("/next-number", response_model=NextInvoiceNumberOut)
def get_next_invoice_number(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_MANAGE)
) -> NextInvoiceNumberOut:
    """The number a new invoice gets if none is typed."""
    return NextInvoiceNumberOut(invoice_number=next_invoice_number(db, org_id=claims.org_id))


@router.get("/vat-options", response_model=VatOptionsOut)
def get_vat_options(
    db: Session = Depends(get_tenant_db), claims: TokenClaims = Depends(_MANAGE)
) -> VatOptionsOut:
    """What the invoice form's VAT dropdown offers."""
    return vat_options(db, claims.org_id)


@router.get("", response_model=list[InvoiceOut])
def list_invoices(
    db: Session = Depends(get_tenant_db), _claims: TokenClaims = Depends(_MANAGE)
) -> list[Invoice]:
    return list(db.scalars(select(Invoice).order_by(Invoice.issue_date.desc())))


@router.get("/{invoice_id}", response_model=InvoiceOut)
def get_invoice(
    invoice_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> Invoice:
    return _get_invoice_or_404(db, invoice_id)


@router.post("/{invoice_id}/send", response_model=InvoiceOut)
def send(
    invoice_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Invoice:
    invoice = _get_invoice_or_404(db, invoice_id)
    try:
        sent = send_invoice(db, invoice, actor_account_id=claims.account_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="invoice.send",
        entity_type="invoice",
        entity_id=sent.id,
    )
    return sent


@router.post("/{invoice_id}/pay", response_model=InvoiceOut)
def pay(
    invoice_id: uuid.UUID,
    body: InvoicePaymentRequest | None = None,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Invoice:
    invoice = _get_invoice_or_404(db, invoice_id)
    try:
        paid = record_invoice_payment(
            db,
            invoice,
            cash_account_code=body.cash_account_code if body is not None else "cash",
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="invoice.pay",
        entity_type="invoice",
        entity_id=paid.id,
        metadata={
            "amount_minor": paid.amount_minor,
            "cash_account_code": body.cash_account_code if body is not None else "cash",
        },
    )
    return paid


@router.post("/{invoice_id}/void", response_model=InvoiceOut)
def void(
    invoice_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> Invoice:
    invoice = _get_invoice_or_404(db, invoice_id)
    try:
        voided = void_invoice(db, invoice, actor_account_id=claims.account_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="invoice.void",
        entity_type="invoice",
        entity_id=voided.id,
    )
    return voided


@router.get("/{invoice_id}/pdf")
def download_invoice_pdf(
    invoice_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> Response:
    invoice, customer, organisation = _get_invoice_customer_org(db, invoice_id)
    pdf_bytes = render_invoice_pdf(organisation=organisation, invoice=invoice, customer=customer)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="invoice-{invoice.invoice_number}.pdf"'
        },
    )


@router.post("/{invoice_id}/email", status_code=status.HTTP_204_NO_CONTENT)
def email_invoice(
    invoice_id: uuid.UUID,
    body: EmailInvoiceRequest,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> None:
    invoice, customer, organisation = _get_invoice_customer_org(db, invoice_id)
    try:
        email_invoice_pdf(organisation=organisation, invoice=invoice, customer=customer, to=body.to)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (RuntimeError, httpx.HTTPError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=f"email delivery failed: {exc}"
        ) from exc


@router.get("/{invoice_id}/payments")
def list_invoice_payments(
    invoice_id: uuid.UUID,
    db: Session = Depends(get_tenant_db),
    _claims: TokenClaims = Depends(_MANAGE),
) -> dict[str, object]:
    invoice = _get_invoice_or_404(db, invoice_id)
    received, outstanding = invoice_balance(db, invoice)
    return {
        "invoice_id": str(invoice.id),
        "total_minor": invoice.total_minor,
        "amount_received_minor": received,
        "balance_due_minor": outstanding,
        "payments": invoice_receipts(db, invoice),
    }


@router.post("/{invoice_id}/payments", status_code=status.HTTP_201_CREATED)
def receive_invoice_payment(
    invoice_id: uuid.UUID,
    body: InvoiceReceiptRequest,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> dict[str, object]:
    invoice = _get_invoice_or_404(db, invoice_id)
    try:
        journal = record_invoice_receipt(
            db,
            invoice,
            amount_minor=body.amount_minor,
            cash_account_code=body.cash_account_code,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="invoice.payment.record",
        entity_type="invoice",
        entity_id=invoice.id,
        metadata={
            "payment_id": str(journal.id),
            "amount_minor": body.amount_minor,
            "cash_account_code": body.cash_account_code,
        },
    )
    received, outstanding = invoice_balance(db, invoice)
    return {
        "payment_id": str(journal.id),
        "amount_minor": body.amount_minor,
        "amount_received_minor": received,
        "balance_due_minor": outstanding,
        "invoice_status": invoice.status.value,
    }


@router.post("/{invoice_id}/payments/{payment_id}/reverse")
def reverse_invoice_payment(
    invoice_id: uuid.UUID,
    payment_id: uuid.UUID,
    body: InvoiceReceiptReversalRequest,
    db: Session = Depends(get_tenant_db),
    claims: TokenClaims = Depends(_MANAGE),
) -> dict[str, object]:
    invoice = _get_invoice_or_404(db, invoice_id)
    try:
        reversal = reverse_invoice_receipt(
            db,
            invoice,
            payment_id=payment_id,
            reason=body.reason,
            actor_account_id=claims.account_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    record_audit_event(
        db,
        org_id=claims.org_id,
        account_id=claims.account_id,
        role=claims.role,
        action="invoice.payment.reverse",
        entity_type="invoice",
        entity_id=invoice.id,
        metadata={
            "payment_id": str(payment_id),
            "reversal_id": str(reversal.id),
            "reason": body.reason,
        },
    )
    received, outstanding = invoice_balance(db, invoice)
    return {
        "reversal_id": str(reversal.id),
        "amount_received_minor": received,
        "balance_due_minor": outstanding,
        "invoice_status": invoice.status.value,
    }
