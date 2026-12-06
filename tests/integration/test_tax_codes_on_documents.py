"""Tax-code-driven tax calculation on vendor bills and customer invoices."""

from datetime import date

from app.compliance.versions.ng_2026_1 import NG_2026_1
from app.domain.accounting.vat import standard_vat_rate_ppm
from app.domain.payroll.wht import compute_wht
from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _headers(email: str) -> dict[str, str]:
    org_id = create_org()
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return headers


def _tax_code(headers: dict[str, str], **body: object) -> dict:
    response = client.post("/api/v1/tax-codes", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_selected_tax_codes_calculate_and_snapshot_bill_and_invoice_tax() -> None:
    headers = _headers("tax-code-documents@example.com")
    vendor = client.post("/api/v1/vendors", headers=headers, json={"name": "Tax-code vendor"})
    customer = client.post("/api/v1/customers", headers=headers, json={"name": "Tax-code customer"})
    assert vendor.status_code == customer.status_code == 201

    vat = _tax_code(
        headers, code="VAT-STD", name="Standard VAT", kind="vat", treatment="standard"
    )
    wht = _tax_code(
        headers, code="WHT-SVC", name="WHT services", kind="wht", rule_category="services"
    )

    amount = 100_000_00
    vat_rate = standard_vat_rate_ppm("NG", date(2026, 9, 1))
    assert vat_rate is not None
    bill_response = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor.json()["id"],
            "bill_number": "TAX-CODE-001",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": amount,
            "vat_tax_code_id": vat["id"],
            "wht_tax_code_id": wht["id"],
        },
    )
    assert bill_response.status_code == 201, bill_response.text
    bill = bill_response.json()
    assert bill["vat_tax_code_id"] == vat["id"]
    assert bill["wht_tax_code_id"] == wht["id"]
    assert bill["vat_rate_ppm"] == vat_rate
    assert bill["vat_minor"] == amount * vat_rate // 1_000_000

    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["wht_amount_minor"] == compute_wht(
        amount, "services", NG_2026_1.wht
    )

    invoice_response = client.post(
        "/api/v1/invoices",
        headers=headers,
        json={
            "customer_id": customer.json()["id"],
            "invoice_number": "TAX-CODE-INV-001",
            "issue_date": "2026-09-01",
            "due_date": "2026-09-30",
            "revenue_account_code": "revenue",
            "amount_minor": amount,
            "vat_tax_code_id": vat["id"],
        },
    )
    assert invoice_response.status_code == 201, invoice_response.text
    invoice = invoice_response.json()
    assert invoice["vat_tax_code_id"] == vat["id"]
    assert invoice["vat_rate_ppm"] == vat_rate
    assert invoice["vat_minor"] == amount * vat_rate // 1_000_000
    assert invoice["total_minor"] == amount + invoice["vat_minor"]


def test_document_tax_code_must_belong_to_the_organisation_and_be_active() -> None:
    headers = _headers("tax-code-document-validation@example.com")
    vat = _tax_code(
        headers, code="VAT-STD", name="Standard VAT", kind="vat", treatment="standard"
    )
    inactive = client.post(f"/api/v1/tax-codes/{vat['id']}/deactivate", headers=headers)
    assert inactive.status_code == 200, inactive.text

    vendor = client.post("/api/v1/vendors", headers=headers, json={"name": "Validation vendor"})
    assert vendor.status_code == 201
    response = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor.json()["id"],
            "bill_number": "INACTIVE-TAX-CODE",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 100_000_00,
            "vat_tax_code_id": vat["id"],
        },
    )
    assert response.status_code == 400
    assert "inactive" in response.json()["detail"]

    active_code = _tax_code(
        headers, code="VAT-FOREIGN", name="Foreign organisation VAT",
        kind="vat", treatment="standard",
    )
    other_headers = _headers("tax-code-document-other-org@example.com")
    other_vendor = client.post(
        "/api/v1/vendors", headers=other_headers, json={"name": "Other organisation vendor"}
    )
    assert other_vendor.status_code == 201
    foreign_response = client.post(
        "/api/v1/bills",
        headers=other_headers,
        json={
            "vendor_id": other_vendor.json()["id"],
            "bill_number": "FOREIGN-TAX-CODE",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 100_000_00,
            "vat_tax_code_id": active_code["id"],
        },
    )
    assert foreign_response.status_code == 400
    assert "not found" in foreign_response.json()["detail"]
