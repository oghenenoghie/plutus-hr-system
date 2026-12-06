from uuid import uuid4

from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _setup(email: str) -> tuple[dict[str, str], str, str, str]:
    org_id = create_org()
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text

    department = client.post(
        "/api/v1/departments", headers=headers, json={"name": "Finance"}
    )
    assert department.status_code == 201, department.text
    vendor = client.post(
        "/api/v1/vendors", headers=headers, json={"name": "Department Test Vendor"}
    )
    assert vendor.status_code == 201, vendor.text
    customer = client.post(
        "/api/v1/customers", headers=headers, json={"name": "Department Test Customer"}
    )
    assert customer.status_code == 201, customer.text
    return headers, department.json()["id"], vendor.json()["id"], customer.json()["id"]


def test_department_is_persisted_on_bill_invoice_and_direct_expenditure() -> None:
    headers, department_id, vendor_id, customer_id = _setup(
        f"department-documents-{uuid4()}@example.com"
    )

    bill = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "department_id": department_id,
            "bill_number": "DEPT-BILL-001",
            "bill_date": "2026-12-01",
            "due_date": "2026-12-31",
            "expense_account_code": "contractor_expense",
            "amount_minor": 125_000,
            "description": "Finance department supplies",
        },
    )
    assert bill.status_code == 201, bill.text
    assert bill.json()["department_id"] == department_id

    invoice = client.post(
        "/api/v1/invoices",
        headers=headers,
        json={
            "customer_id": customer_id,
            "department_id": department_id,
            "invoice_number": "DEPT-INV-001",
            "issue_date": "2026-12-01",
            "due_date": "2026-12-31",
            "revenue_account_code": "revenue",
            "amount_minor": 250_000,
            "description": "Finance department services",
        },
    )
    assert invoice.status_code == 201, invoice.text
    assert invoice.json()["department_id"] == department_id

    accounts = client.get("/api/v1/chart-of-accounts", headers=headers)
    assert accounts.status_code == 200, accounts.text
    expense_account_id = next(
        row["id"] for row in accounts.json() if row["code"] == "contractor_expense"
    )
    expenditure = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": expense_account_id,
            "department_id": department_id,
            "payment_method": "cash",
            "category": "Office supplies",
            "description": "Finance department stationery",
            "amount_minor": 75_000,
            "expenditure_date": "2026-12-01",
        },
    )
    assert expenditure.status_code == 201, expenditure.text
    assert expenditure.json()["department_id"] == department_id


def test_accounting_documents_reject_a_department_from_another_organisation() -> None:
    headers, _department_id, vendor_id, _customer_id = _setup(
        f"department-owner-{uuid4()}@example.com"
    )
    other_headers, other_department_id, _other_vendor, _other_customer = _setup(
        f"department-other-{uuid4()}@example.com"
    )
    assert other_headers

    response = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "department_id": other_department_id,
            "bill_number": "DEPT-CROSS-ORG-001",
            "bill_date": "2026-12-01",
            "due_date": "2026-12-31",
            "expense_account_code": "contractor_expense",
            "amount_minor": 125_000,
            "description": "Must not accept a foreign department",
        },
    )
    assert response.status_code == 400
    assert "department" in response.json()["detail"].lower()
