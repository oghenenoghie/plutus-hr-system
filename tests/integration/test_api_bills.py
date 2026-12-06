from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _admin_headers(org_id, email: str = "bill-admin@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def _setup(email: str) -> tuple[dict[str, str], str]:
    org_id = create_org()
    headers = _admin_headers(org_id, email=email)
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    vendor = client.post("/api/v1/vendors", headers=headers, json={"name": "Acme Supplies"})
    assert vendor.status_code == 201, vendor.text
    return headers, vendor.json()["id"]


def _create_bill(headers: dict[str, str], vendor_id: str, bill_number: str = "INV-001") -> dict:
    response = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": bill_number,
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 500_000_00,
            "description": "September office supplies",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_bill_lifecycle_draft_to_approved_to_paid_posts_balanced_ledger_entries() -> None:
    headers, vendor_id = _setup("bill-admin1@example.com")
    bill = _create_bill(headers, vendor_id)
    assert bill["status"] == "draft"

    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    paid = client.post(f"/api/v1/bills/{bill['id']}/pay", headers=headers)
    assert paid.status_code == 200, paid.text
    assert paid.json()["status"] == "paid"
    assert paid.json()["paid_at"] is not None

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["contractor_expense"]["balance_minor"] == 500_000_00
    assert by_account["accounts_payable"]["balance_minor"] == 0
    assert by_account["cash"]["balance_minor"] == -500_000_00


def test_bill_cannot_be_paid_before_approval() -> None:
    headers, vendor_id = _setup("bill-admin2@example.com")
    bill = _create_bill(headers, vendor_id)

    response = client.post(f"/api/v1/bills/{bill['id']}/pay", headers=headers)
    assert response.status_code == 400
    assert "approved" in response.json()["detail"]


def test_bill_cannot_be_approved_twice() -> None:
    headers, vendor_id = _setup("bill-admin3@example.com")
    bill = _create_bill(headers, vendor_id)

    client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    second = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert second.status_code == 400


def test_approved_bill_void_posts_a_reversal_and_cannot_be_reversed_twice() -> None:
    headers, vendor_id = _setup("bill-admin4@example.com")
    bill = _create_bill(headers, vendor_id)
    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    voided = client.post(f"/api/v1/bills/{bill['id']}/void", headers=headers)
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "void"
    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["contractor_expense"]["balance_minor"] == 0
    assert by_account["accounts_payable"]["balance_minor"] == 0
    duplicate = client.post(f"/api/v1/bills/{bill['id']}/void", headers=headers)
    assert duplicate.status_code == 400
    draft_bill = _create_bill(headers, vendor_id, bill_number="INV-002")
    draft_voided = client.post(f"/api/v1/bills/{draft_bill['id']}/void", headers=headers)
    assert draft_voided.status_code == 200
    assert draft_voided.json()["status"] == "void"


def test_paid_bill_void_reverses_payment_and_approval_journals() -> None:
    headers, vendor_id = _setup("bill-admin-paid-void@example.com")
    bill = _create_bill(headers, vendor_id)
    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    paid = client.post(f"/api/v1/bills/{bill['id']}/pay", headers=headers)
    assert paid.status_code == 200, paid.text

    voided = client.post(f"/api/v1/bills/{bill['id']}/void", headers=headers)
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "void"
    assert voided.json()["paid_minor"] == 0

    payments = client.get(f"/api/v1/bills/{bill['id']}/payments", headers=headers)
    assert payments.status_code == 200, payments.text
    assert len(payments.json()) == 2
    assert sum(1 for item in payments.json() if item["reversal_of_id"] is not None) == 1

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["contractor_expense"]["balance_minor"] == 0
    assert by_account["accounts_payable"]["balance_minor"] == 0
    assert by_account["cash"]["balance_minor"] == 0


def test_bill_with_vat_posts_input_vat_and_inflates_the_payable() -> None:
    headers, vendor_id = _setup("bill-admin8@example.com")
    created = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "VAT-1",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 100_000_00,
            "vat_minor": 7_500_00,
        },
    )
    assert created.status_code == 201, created.text
    bill = created.json()
    assert bill["net_payable_minor"] == 107_500_00

    client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    paid = client.post(f"/api/v1/bills/{bill['id']}/pay", headers=headers)
    assert paid.status_code == 200, paid.text

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["contractor_expense"]["balance_minor"] == 100_000_00
    assert by_account["vat_receivable"]["balance_minor"] == 7_500_00
    assert by_account["accounts_payable"]["balance_minor"] == 0
    assert by_account["cash"]["balance_minor"] == -107_500_00


def test_bill_with_wht_category_withholds_tax_and_reduces_the_payable() -> None:
    headers, vendor_id = _setup("bill-admin9@example.com")
    created = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "WHT-1",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 100_000_00,
            "wht_category": "services",
        },
    )
    assert created.status_code == 201, created.text
    bill = created.json()
    assert bill["wht_amount_minor"] == 0  # not yet computed before approval

    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    approved_body = approved.json()
    # "services" is a 10% WHT category in NG_2026_1.
    assert approved_body["wht_amount_minor"] == 10_000_00
    assert approved_body["net_payable_minor"] == 90_000_00

    paid = client.post(f"/api/v1/bills/{bill['id']}/pay", headers=headers)
    assert paid.status_code == 200, paid.text

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["contractor_expense"]["balance_minor"] == 100_000_00
    assert by_account["wht_payable"]["balance_minor"] == -10_000_00
    assert by_account["accounts_payable"]["balance_minor"] == 0
    assert by_account["cash"]["balance_minor"] == -90_000_00


def test_bill_rejects_unknown_wht_category() -> None:
    headers, vendor_id = _setup("bill-admin10@example.com")
    bill = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "WHT-2",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 100_000_00,
            "wht_category": "not_a_real_category",
        },
    ).json()

    denied = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert denied.status_code == 400


def test_bill_rejects_unknown_expense_account() -> None:
    headers, vendor_id = _setup("bill-admin5@example.com")

    response = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "INV-003",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "not_a_real_account",
            "amount_minor": 1_000_00,
        },
    )
    assert response.status_code == 400


def test_bill_supports_partial_payments_and_full_payment_reversal() -> None:
    headers, vendor_id = _setup("bill-partial-payments@example.com")
    bill = _create_bill(headers, vendor_id, "PARTIAL-001")
    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text

    first = client.post(
        f"/api/v1/bills/{bill['id']}/pay",
        headers=headers,
        json={"amount_minor": 200_000_00},
    )
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "partially_paid"
    assert first.json()["paid_minor"] == 200_000_00
    assert first.json()["outstanding_minor"] == 300_000_00
    payment = client.get(f"/api/v1/bills/{bill['id']}/payments", headers=headers)
    assert payment.status_code == 200, payment.text
    payment_id = payment.json()[0]["id"]

    overpay = client.post(
        f"/api/v1/bills/{bill['id']}/pay",
        headers=headers,
        json={"amount_minor": 300_000_01},
    )
    assert overpay.status_code == 400

    second = client.post(
        f"/api/v1/bills/{bill['id']}/pay",
        headers=headers,
        json={"amount_minor": 300_000_00},
    )
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "paid"
    assert second.json()["outstanding_minor"] == 0

    reversed_payment = client.post(
        f"/api/v1/bills/{bill['id']}/payments/{payment_id}/reverse",
        headers=headers,
        json={"reason": "Bank transfer returned"},
    )
    assert reversed_payment.status_code == 200, reversed_payment.text
    assert reversed_payment.json()["status"] == "partially_paid"
    assert reversed_payment.json()["paid_minor"] == 300_000_00
    assert reversed_payment.json()["outstanding_minor"] == 200_000_00

    duplicate = client.post(
        f"/api/v1/bills/{bill['id']}/payments/{payment_id}/reverse",
        headers=headers,
        json={"reason": "Duplicate reversal must be blocked"},
    )
    assert duplicate.status_code == 400

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["accounts_payable"]["balance_minor"] == -200_000_00
    assert by_account["cash"]["balance_minor"] == -300_000_00


def test_partially_paid_bill_void_reverses_payment_and_approval_journals() -> None:
    headers, vendor_id = _setup("bill-partial-void@example.com")
    bill = _create_bill(headers, vendor_id, "PARTIAL-VOID-001")
    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    payment = client.post(
        f"/api/v1/bills/{bill['id']}/pay",
        headers=headers,
        json={"amount_minor": 100_000_00},
    )
    assert payment.status_code == 200, payment.text

    voided = client.post(f"/api/v1/bills/{bill['id']}/void", headers=headers)
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "void"
    assert voided.json()["paid_minor"] == 0

    payments = client.get(f"/api/v1/bills/{bill['id']}/payments", headers=headers)
    assert payments.status_code == 200, payments.text
    assert len(payments.json()) == 2
    assert payments.json()[1]["reversal_of_id"] is not None

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    by_account = {line["account"]: line for line in trial_balance.json()}
    assert by_account["contractor_expense"]["balance_minor"] == 0
    assert by_account["accounts_payable"]["balance_minor"] == 0
    assert by_account["cash"]["balance_minor"] == 0


def test_bill_can_be_classified_by_an_expenditure_category() -> None:
    headers, vendor_id = _setup("bill-category-link@example.com")
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers).json()
    expense = next(account for account in accounts if account["code"] == "contractor_expense")
    category = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "expenditure",
            "code": "PROFESSIONAL_FEES",
            "name": "Professional fees",
            "chart_account_id": expense["id"],
        },
    )
    assert category.status_code == 201, category.text
    created = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "CAT-001",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "accounting_category_id": category.json()["id"],
            "amount_minor": 50_000,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["accounting_category_id"] == category.json()["id"]


def test_bill_rejects_category_when_expense_account_does_not_match() -> None:
    headers, vendor_id = _setup("bill-category-mismatch@example.com")
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers).json()
    contractor_expense = next(
        account for account in accounts if account["code"] == "contractor_expense"
    )
    category = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "expenditure",
            "code": "CONSULTING",
            "name": "Consulting",
            "chart_account_id": contractor_expense["id"],
        },
    )
    assert category.status_code == 201, category.text
    rejected = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "CAT-MISMATCH",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "employee_expense",
            "accounting_category_id": category.json()["id"],
            "amount_minor": 10_000,
        },
    )
    assert rejected.status_code == 400
    assert "match" in rejected.json()["detail"]


def test_vendor_bill_attachments_upload_privately_and_are_audited() -> None:
    headers, vendor_id = _setup("bill-attachment-admin@example.com")
    bill = _create_bill(headers, vendor_id, bill_number="ATTACH-001")
    uploaded = client.post(
        f"/api/v1/bills/{bill['id']}/attachments/upload",
        headers=headers,
        files={"file": ("supplier-invoice.pdf", b"%PDF-1.4 vendor invoice", "application/pdf")},
        data={"title": "Original supplier invoice"},
    )
    assert uploaded.status_code == 201, uploaded.text
    attachment = uploaded.json()
    assert attachment["bill_id"] == bill["id"]
    assert attachment["file_name"] == "supplier-invoice.pdf"
    assert attachment["content_type"] == "application/pdf"
    assert attachment["size_bytes"] == len(b"%PDF-1.4 vendor invoice")
    assert "/api/v1/storage/local/" in attachment["storage_url"]

    listed = client.get(f"/api/v1/bills/{bill['id']}/attachments", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()] == [attachment["id"]]
    opened = client.get(listed.json()[0]["storage_url"])
    assert opened.status_code == 200
    assert opened.content == b"%PDF-1.4 vendor invoice"

    invalid = client.post(
        f"/api/v1/bills/{bill['id']}/attachments/upload",
        headers=headers,
        files={"file": ("malware.exe", b"MZ", "application/x-msdownload")},
        data={"title": "Invalid file"},
    )
    assert invalid.status_code == 400


def test_bill_number_is_unique_per_vendor_not_across_the_organisation() -> None:
    headers, vendor_id = _setup("bill-vendor-number-scope@example.com")
    _create_bill(headers, vendor_id, bill_number="SUPPLIER-INV-001")

    duplicate_for_same_vendor = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "SUPPLIER-INV-001",
            "bill_date": "2026-09-01",
            "due_date": "2026-09-30",
            "expense_account_code": "contractor_expense",
            "amount_minor": 125_000_00,
        },
    )
    assert duplicate_for_same_vendor.status_code == 400

    other_vendor = client.post(
        "/api/v1/vendors",
        headers=headers,
        json={"name": "Second Supplier"},
    )
    assert other_vendor.status_code == 201, other_vendor.text

    same_number_for_other_vendor = _create_bill(
        headers, other_vendor.json()["id"], bill_number="SUPPLIER-INV-001"
    )
    assert same_number_for_other_vendor["bill_number"] == "SUPPLIER-INV-001"
    assert same_number_for_other_vendor["vendor_id"] == other_vendor.json()["id"]


def test_bill_maker_cannot_approve_when_a_workflow_is_configured() -> None:
    org_id = create_org()
    maker_id = create_account_with_membership(
        org_id, Role.ADMIN, email="bill-maker-checker-maker@example.com"
    )
    maker_tokens = login_with_mfa(maker_id, "bill-maker-checker-maker@example.com", Role.ADMIN)
    maker = auth_headers(maker_tokens["access_token"])
    checker_id = create_account_with_membership(
        org_id, Role.ACCOUNTANT, email="bill-maker-checker-checker@example.com"
    )
    checker_tokens = login_with_mfa(
        checker_id, "bill-maker-checker-checker@example.com", Role.ACCOUNTANT
    )
    checker = auth_headers(checker_tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=maker)
    assert seeded.status_code == 200, seeded.text
    vendor = client.post("/api/v1/vendors", headers=maker, json={"name": "Maker Checker Vendor"})
    assert vendor.status_code == 201, vendor.text

    configured = client.put(
        "/api/v1/approval-workflow-steps/bill",
        headers=maker,
        json=[{"eligibility_type": "specific_person", "eligible_account_id": checker_id}],
    )
    assert configured.status_code == 200, configured.text

    bill = _create_bill(maker, vendor.json()["id"], "MAKER-CHECKER-001")
    refused = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=maker)
    assert refused.status_code == 403
    assert "maker cannot approve" in refused.json()["detail"]

    approved = client.post(f"/api/v1/bills/{bill['id']}/approve", headers=checker)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

