from app.models import LiabilityScheme, Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_employee,
    create_org,
    login,
    login_with_mfa,
)


def _admin_headers(org_id, email: str = "wht-admin@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.PAYROLL_MANAGER, email=email)
    tokens = login_with_mfa(account_id, email, Role.PAYROLL_MANAGER)
    return auth_headers(tokens["access_token"])


def test_wht_resolved_by_category_not_a_flat_rate() -> None:
    # Same figures as tests/golden/test_schemes.py's
    # test_wht_resolved_by_category_not_a_flat_rate, exercised end to end
    # through the API: goods 5%, services 10%.
    org_id = create_org()
    headers = _admin_headers(org_id)

    contractor = client.post(
        "/api/v1/contractors",
        headers=headers,
        json={"name": "Acme Supplies Ltd", "tin": "98765432-0001"},
    )
    assert contractor.status_code == 201, contractor.text
    contractor_id = contractor.json()["id"]

    goods = client.post(
        f"/api/v1/contractors/{contractor_id}/payments",
        headers=headers,
        json={
            "category": "goods",
            "gross_amount_minor": 100_000_000,
            "payment_date": "2026-01-15",
        },
    )
    assert goods.status_code == 201, goods.text
    goods_body = goods.json()
    assert goods_body["wht_amount_minor"] == 5_000_000
    assert goods_body["net_amount_minor"] == 95_000_000
    assert goods_body["due_date"] == "2026-02-21"
    assert goods_body["certificate_number"] == f"WHT-{goods_body['id']}"

    services = client.post(
        f"/api/v1/contractors/{contractor_id}/payments",
        headers=headers,
        json={
            "category": "services",
            "gross_amount_minor": 100_000_000,
            "payment_date": "2026-01-15",
        },
    )
    assert services.status_code == 201, services.text
    services_body = services.json()
    assert services_body["wht_amount_minor"] == 10_000_000
    assert services_body["net_amount_minor"] == 90_000_000
    assert services_body["certificate_number"] != goods_body["certificate_number"]

    payments = client.get(f"/api/v1/contractors/{contractor_id}/payments", headers=headers)
    assert payments.status_code == 200
    assert len(payments.json()) == 2


def test_payment_blocked_without_contractor_tin() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-admin2@example.com")

    contractor = client.post(
        "/api/v1/contractors", headers=headers, json={"name": "No TIN Ventures"}
    )
    assert contractor.status_code == 201
    contractor_id = contractor.json()["id"]

    payment = client.post(
        f"/api/v1/contractors/{contractor_id}/payments",
        headers=headers,
        json={
            "category": "services",
            "gross_amount_minor": 100_000_00,
            "payment_date": "2026-01-15",
        },
    )
    assert payment.status_code == 400
    assert "TIN" in payment.json()["detail"]

    # Adding a TIN afterwards unblocks it.
    update = client.patch(
        f"/api/v1/contractors/{contractor_id}", headers=headers, json={"tin": "11122233-0001"}
    )
    assert update.status_code == 200
    retried = client.post(
        f"/api/v1/contractors/{contractor_id}/payments",
        headers=headers,
        json={
            "category": "services",
            "gross_amount_minor": 100_000_00,
            "payment_date": "2026-01-15",
        },
    )
    assert retried.status_code == 201


def test_unknown_wht_category_is_rejected() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-admin3@example.com")

    contractor = client.post(
        "/api/v1/contractors",
        headers=headers,
        json={"name": "Consulting Co", "tin": "55566677-0001"},
    )
    contractor_id = contractor.json()["id"]

    payment = client.post(
        f"/api/v1/contractors/{contractor_id}/payments",
        headers=headers,
        json={
            "category": "rent",
            "gross_amount_minor": 100_000_00,
            "payment_date": "2026-01-15",
        },
    )
    assert payment.status_code == 400


def test_wht_payment_creates_statutory_liability() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-admin4@example.com")

    contractor = client.post(
        "/api/v1/contractors",
        headers=headers,
        json={"name": "Materials Supplier", "tin": "44455566-0001"},
    )
    contractor_id = contractor.json()["id"]

    payment = client.post(
        f"/api/v1/contractors/{contractor_id}/payments",
        headers=headers,
        json={
            "category": "goods",
            "gross_amount_minor": 200_000_00,
            "payment_date": "2026-03-10",
        },
    )
    assert payment.status_code == 201, payment.text

    liabilities = client.get("/api/v1/statutory-liabilities", headers=headers)
    assert liabilities.status_code == 200
    wht_liabilities = [
        liability
        for liability in liabilities.json()
        if liability["scheme"] == LiabilityScheme.WHT.value
    ]
    assert len(wht_liabilities) == 1
    liability = wht_liabilities[0]
    assert liability["amount_minor"] == 1_000_000  # 5% of 200,000.00 naira
    assert liability["due_date"] == "2026-04-21"
    assert liability["status"] == "pending"


def test_employee_role_cannot_manage_contractors() -> None:
    org_id = create_org()
    email = "just-an-employee@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    create_employee(org_id, account_id=account_id)
    headers = auth_headers(login(email)["access_token"])

    response = client.post("/api/v1/contractors", headers=headers, json={"name": "Should Not Work"})
    assert response.status_code == 403


def test_create_contractor_accepts_onboarding_fields() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-admin-onboarding@example.com")

    contractor = client.post(
        "/api/v1/contractors",
        headers=headers,
        json={
            "name": "Onboarded Contractor Ltd",
            "tin": "11122233-0001",
            "email": "hello@onboarded.example.com",
            "phone": "+2348012345678",
            "engagement_start_date": "2026-01-01",
            "engagement_end_date": "2026-12-31",
        },
    )
    assert contractor.status_code == 201, contractor.text
    body = contractor.json()
    assert body["email"] == "hello@onboarded.example.com"
    assert body["engagement_start_date"] == "2026-01-01"
    assert body["engagement_end_date"] == "2026-12-31"


def test_invoice_lifecycle_from_draft_to_paid_creates_wht_payment() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-admin-invoice@example.com")

    contractor = client.post(
        "/api/v1/contractors",
        headers=headers,
        json={"name": "Invoicing Contractor Ltd", "tin": "22233344-0001"},
    )
    assert contractor.status_code == 201, contractor.text
    contractor_id = contractor.json()["id"]

    invoice = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices",
        headers=headers,
        json={
            "invoice_number": "INV-001",
            "amount_minor": 100_000_000,
            "invoice_date": "2026-01-10",
        },
    )
    assert invoice.status_code == 201, invoice.text
    invoice_id = invoice.json()["id"]
    assert invoice.json()["status"] == "draft"
    assert invoice.json()["wht_payment_id"] is None

    # Paying a draft invoice directly (skipping submission) is rejected.
    premature_pay = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/pay",
        headers=headers,
        json={"category": "services", "payment_date": "2026-01-15"},
    )
    assert premature_pay.status_code == 400

    submitted = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/submit", headers=headers
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "submitted"

    # Submitting again from submitted is rejected.
    resubmit = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/submit", headers=headers
    )
    assert resubmit.status_code == 400

    # The invoice payment must use the selected company bank account.
    admin_email = "wht-invoice-coa-admin@example.com"
    admin_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    admin_tokens = login_with_mfa(admin_id, admin_email, Role.ADMIN)
    admin_headers = auth_headers(admin_tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=admin_headers)
    assert seeded.status_code == 200, seeded.text
    bank_account = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Test Commercial Bank",
            "account_number": "0123456789",
            "account_name": "Plutus Operating Account",
            "chart_account_code": "cash",
        },
    )
    assert bank_account.status_code == 201, bank_account.text

    wrong_bank = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/pay",
        headers=headers,
        json={
            "category": "services",
            "payment_date": "2026-01-15",
            "company_bank_account_id": "00000000-0000-0000-0000-000000000001",
        },
    )
    assert wrong_bank.status_code == 400

    paid = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/pay",
        headers=headers,
        json={
            "category": "services",
            "payment_date": "2026-01-15",
            "company_bank_account_id": bank_account.json()["id"],
        },
    )
    assert paid.status_code == 200, paid.text
    paid_body = paid.json()
    assert paid_body["status"] == "paid"
    assert paid_body["wht_payment_id"] is not None

    payments = client.get(f"/api/v1/contractors/{contractor_id}/payments", headers=headers)
    assert payments.status_code == 200
    assert len(payments.json()) == 1
    assert payments.json()[0]["id"] == paid_body["wht_payment_id"]
    assert payments.json()[0]["gross_amount_minor"] == 100_000_000

    invoices = client.get(f"/api/v1/contractors/{contractor_id}/invoices", headers=headers)
    assert invoices.status_code == 200
    assert len(invoices.json()) == 1
    assert invoices.json()[0]["status"] == "paid"


def test_paying_an_invoice_without_contractor_tin_is_rejected() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-admin-notin@example.com")

    contractor = client.post(
        "/api/v1/contractors", headers=headers, json={"name": "No TIN Contractor"}
    )
    assert contractor.status_code == 201, contractor.text
    contractor_id = contractor.json()["id"]

    invoice = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices",
        headers=headers,
        json={
            "invoice_number": "INV-100",
            "amount_minor": 50_000_00,
            "invoice_date": "2026-01-10",
        },
    )
    assert invoice.status_code == 201, invoice.text
    invoice_id = invoice.json()["id"]

    submitted = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/submit", headers=headers
    )
    assert submitted.status_code == 200, submitted.text

    paid = client.post(
        f"/api/v1/contractors/{contractor_id}/invoices/{invoice_id}/pay",
        headers=headers,
        json={"category": "services", "payment_date": "2026-01-15"},
    )
    assert paid.status_code == 400
    assert "TIN" in paid.json()["detail"]


def test_a_contractor_payment_cannot_land_in_a_locked_period() -> None:
    # D13: contractor payments write the ledger directly, so they check the
    # accounting lock date themselves.
    org_id = create_org()
    headers = _admin_headers(org_id, email="wht-lock@example.com")
    owner_email = "wht-lock-admin@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=owner_email)
    owner = auth_headers(login(owner_email)["access_token"])
    contractor = client.post(
        "/api/v1/contractors",
        headers=headers,
        json={"name": "Acme Supplies Ltd", "tin": "98765432-0001"},
    )
    assert contractor.status_code == 201, contractor.text
    locked = client.patch(
        "/api/v1/accounting-settings", headers=owner, json={"lock_date": "2026-01-31"}
    )
    assert locked.status_code == 200, locked.text

    payment = {"category": "goods", "gross_amount_minor": 100_000_000}
    refused = client.post(
        f"/api/v1/contractors/{contractor.json()['id']}/payments",
        headers=headers,
        json={**payment, "payment_date": "2026-01-15"},
    )
    assert refused.status_code == 400
    assert "locked period" in refused.json()["detail"]
    allowed = client.post(
        f"/api/v1/contractors/{contractor.json()['id']}/payments",
        headers=headers,
        json={**payment, "payment_date": "2026-02-02"},
    )
    assert allowed.status_code == 201, allowed.text
