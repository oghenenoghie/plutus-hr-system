"""Direct receipts: income received without an invoice."""

import uuid

from app.models import Role
from app.services.posting import today_lagos
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
    login_with_mfa,
)


def _headers() -> dict[str, str]:
    org_id = create_org()
    email = f"direct-receipt-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=email)
    headers = auth_headers(login(email)["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return headers


def _accounts(headers: dict[str, str]) -> dict[str, dict]:
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers)
    assert accounts.status_code == 200, accounts.text
    return {row["code"]: row for row in accounts.json()}


def _category(
    headers: dict[str, str],
    *,
    code: str = "INC-003",
    name: str = "Interest income",
    category_type: str = "income",
) -> dict:
    accounts = _accounts(headers)
    account = accounts["revenue"] if category_type == "income" else accounts["employee_expense"]
    created = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": category_type,
            "code": code,
            "name": name,
            "chart_account_id": account["id"],
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _receipt(headers: dict[str, str], **overrides: object) -> object:
    body = {
        "payment_method": "cash",
        "description": "Interest on the deposit account",
        "payer": "Test Bank",
        "reference": "INT-NOV",
        "amount_minor": 100_000,
        "receipt_date": "2026-11-30",
        **overrides,
    }
    return client.post("/api/v1/direct-receipts", headers=headers, json=body)


def _journal(headers: dict[str, str], journal_id: str) -> dict:
    journal = client.get(f"/api/v1/general-ledger/journals/{journal_id}", headers=headers)
    assert journal.status_code == 200, journal.text
    return journal.json()


def _lines(journal: dict) -> dict[str, tuple[int, int]]:
    return {
        line["account"]: (line["debit_minor"], line["credit_minor"]) for line in journal["lines"]
    }


def test_cash_receipt_with_vat_posts_cash_revenue_and_output_vat() -> None:
    headers = _headers()
    category = _category(headers)
    response = _receipt(
        headers, income_category_id=category["id"], amount_minor=100_000, vat_minor=7_500
    )
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["status"] == "posted"
    assert receipt["category"] == "Interest income"
    assert receipt["revenue_account_code"] == "revenue"
    assert receipt["payment_account_code"] == "cash"
    assert (receipt["amount_minor"], receipt["vat_minor"], receipt["total_minor"]) == (
        100_000,
        7_500,
        107_500,
    )

    journal = _journal(headers, receipt["journal_entry_id"])
    assert journal["source_type"] == "receipt"
    assert journal["source_event"] == "direct_receipt.received"
    assert str(journal["source_id"]) == receipt["id"]
    assert journal["entry_date"] == "2026-11-30"
    assert _lines(journal) == {
        "cash": (107_500, 0),
        "revenue": (0, 100_000),
        "vat_payable": (0, 7_500),
    }

    listed = client.get("/api/v1/direct-receipts", headers=headers)
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [receipt["id"]]

    audit = client.get("/api/v1/audit-log?action=direct_receipt.create", headers=headers)
    assert audit.status_code == 200, audit.text
    assert [row["entity_id"] for row in audit.json()] == [receipt["id"]]


def test_receipt_without_vat_has_no_output_vat_line() -> None:
    headers = _headers()
    category = _category(headers)
    response = _receipt(headers, income_category_id=category["id"], amount_minor=40_000)
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["vat_minor"] == 0
    assert _lines(_journal(headers, receipt["journal_entry_id"])) == {
        "cash": (40_000, 0),
        "revenue": (0, 40_000),
    }


def test_bank_receipt_debits_the_selected_company_bank_account() -> None:
    headers = _headers()
    category = _category(headers)
    ledger = client.post(
        "/api/v1/chart-of-accounts",
        headers=headers,
        json={"code": "operating_bank", "name": "Operating Bank", "type": "asset"},
    )
    assert ledger.status_code == 201, ledger.text
    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Test Bank",
            "account_number": "0099887766",
            "account_name": "Operating Account",
            "chart_account_code": "operating_bank",
        },
    )
    assert bank.status_code == 201, bank.text

    response = _receipt(
        headers,
        income_category_id=category["id"],
        payment_method="bank",
        bank_account_id=bank.json()["id"],
        amount_minor=250_000,
    )
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["bank_account_id"] == bank.json()["id"]
    assert receipt["payment_account_code"] == "operating_bank"
    assert _lines(_journal(headers, receipt["journal_entry_id"])) == {
        "operating_bank": (250_000, 0),
        "revenue": (0, 250_000),
    }


def test_receipt_is_cancelled_by_reversing_its_journal() -> None:
    headers = _headers()
    category = _category(headers)
    receipt = _receipt(
        headers, income_category_id=category["id"], amount_minor=60_000, vat_minor=4_500
    ).json()

    no_reason = client.post(
        f"/api/v1/direct-receipts/{receipt['id']}/cancel", headers=headers, json={"reason": ""}
    )
    assert no_reason.status_code == 422

    cancelled = client.post(
        f"/api/v1/direct-receipts/{receipt['id']}/cancel",
        headers=headers,
        json={"reason": "Recorded twice"},
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["cancellation_reason"] == "Recorded twice"
    assert body["cancelled_at"] is not None

    reversal = _journal(headers, body["reversal_journal_entry_id"])
    assert reversal["reversal_of_id"] == receipt["journal_entry_id"]
    assert reversal["reversal_reason"] == "Recorded twice"
    # Dated today: the receipt's own date has passed.
    assert reversal["entry_date"] == today_lagos().isoformat()
    assert _lines(reversal) == {
        "cash": (0, 64_500),
        "revenue": (60_000, 0),
        "vat_payable": (4_500, 0),
    }
    # The original journal is untouched.
    assert _lines(_journal(headers, receipt["journal_entry_id"])) == {
        "cash": (64_500, 0),
        "revenue": (0, 60_000),
        "vat_payable": (0, 4_500),
    }

    again = client.post(
        f"/api/v1/direct-receipts/{receipt['id']}/cancel",
        headers=headers,
        json={"reason": "Again"},
    )
    assert again.status_code == 400
    assert "already been cancelled" in again.json()["detail"]

    missing = client.post(
        f"/api/v1/direct-receipts/{uuid.uuid4()}/cancel", headers=headers, json={"reason": "x"}
    )
    assert missing.status_code == 404

    listed = client.get("/api/v1/direct-receipts", headers=headers).json()
    assert [row["status"] for row in listed] == ["cancelled"]
    audit = client.get("/api/v1/audit-log?action=direct_receipt.cancel", headers=headers)
    assert [row["entity_id"] for row in audit.json()] == [receipt["id"]]


def test_receipt_journal_is_cancelled_from_its_receipt_not_reversed_directly() -> None:
    headers = _headers()
    category = _category(headers)
    receipt = _receipt(headers, income_category_id=category["id"], amount_minor=10_000).json()

    refused = client.post(
        f"/api/v1/general-ledger/journal-entries/{receipt['journal_entry_id']}/reverse",
        headers=headers,
        json={"reason": "Posted to the wrong account"},
    )
    assert refused.status_code == 409, refused.text
    assert "Cancel the receipt from Direct Receipts" in refused.json()["detail"]
    assert client.get("/api/v1/direct-receipts", headers=headers).json()[0]["status"] == "posted"


def test_receipt_needs_an_active_income_category_of_the_organisation() -> None:
    headers = _headers()
    expenditure = _category(
        headers, code="EXP-011", name="Office supplies", category_type="expenditure"
    )
    other = _category(_headers())
    income = _category(headers)

    for category_id in (expenditure["id"], other["id"], str(uuid.uuid4())):
        refused = _receipt(headers, income_category_id=category_id)
        assert refused.status_code == 400, refused.text
        assert "active income category" in refused.json()["detail"]

    deactivated = client.patch(
        f"/api/v1/accounting-categories/{income['id']}", headers=headers, json={"is_active": False}
    )
    assert deactivated.status_code == 200, deactivated.text
    assert _receipt(headers, income_category_id=income["id"]).status_code == 400

    assert client.get("/api/v1/direct-receipts", headers=headers).json() == []


def test_receipt_rejects_bad_amounts_and_bank_choices() -> None:
    headers = _headers()
    category = _category(headers)
    assert _receipt(headers, income_category_id=category["id"], amount_minor=0).status_code == 422
    assert _receipt(headers, income_category_id=category["id"], vat_minor=-1).status_code == 422
    missing_bank = _receipt(headers, income_category_id=category["id"], payment_method="bank")
    assert missing_bank.status_code == 422
    unknown_bank = _receipt(
        headers,
        income_category_id=category["id"],
        payment_method="bank",
        bank_account_id=str(uuid.uuid4()),
    )
    assert unknown_bank.status_code == 400
    assert "bank account not found" in unknown_bank.json()["detail"]


def test_receipt_and_its_cancellation_respect_closed_periods() -> None:
    org_id = create_org()
    email = f"direct-receipt-periods-{uuid.uuid4()}@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    headers = auth_headers(login_with_mfa(account_id, email, Role.ADMIN)["access_token"])
    assert client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers).is_success
    category = _category(headers)
    today = today_lagos()
    generated = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": today.year, "start_month": 1},
    )
    assert generated.status_code == 201, generated.text
    periods = generated.json()
    january = periods[0]
    current = next(p for p in periods if p["start_date"] <= today.isoformat() <= p["end_date"])

    assert client.post(
        f"/api/v1/accounting-periods/{january['id']}/close", headers=headers
    ).is_success
    in_closed = _receipt(
        headers, income_category_id=category["id"], receipt_date=f"{today.year}-01-15"
    )
    assert in_closed.status_code == 400
    assert "closed accounting period" in in_closed.json()["detail"]

    receipt = _receipt(
        headers, income_category_id=category["id"], receipt_date=today.isoformat()
    ).json()
    assert client.post(
        f"/api/v1/accounting-periods/{current['id']}/close", headers=headers
    ).is_success
    refused = client.post(
        f"/api/v1/direct-receipts/{receipt['id']}/cancel",
        headers=headers,
        json={"reason": "Wrong account"},
    )
    assert refused.status_code == 400
    assert "closed accounting period" in refused.json()["detail"]
    assert client.get("/api/v1/direct-receipts", headers=headers).json()[0]["status"] == "posted"


def test_direct_receipts_are_restricted_to_accounting_roles() -> None:
    org_id = create_org()
    for role in (Role.EMPLOYEE, Role.AUDITOR):
        email = f"direct-receipt-{role.value}-{uuid.uuid4()}@example.com"
        account_id = create_account_with_membership(org_id, role, email=email)
        tokens = login_with_mfa(account_id, email, role) if role == Role.AUDITOR else login(email)
        headers = auth_headers(tokens["access_token"])
        assert client.get("/api/v1/direct-receipts", headers=headers).status_code == 403
        assert _receipt(headers, income_category_id=str(uuid.uuid4())).status_code == 403


def test_vat_report_counts_direct_receipts_that_charged_vat() -> None:
    headers = _headers()
    category = _category(headers)
    with_vat = _receipt(
        headers,
        income_category_id=category["id"],
        amount_minor=200_000,
        vat_minor=15_000,
        reference="SCRAP-1",
        payer="Scrap buyer",
    ).json()
    _receipt(headers, income_category_id=category["id"], amount_minor=30_000)
    cancelled = _receipt(
        headers, income_category_id=category["id"], amount_minor=50_000, vat_minor=3_750
    ).json()
    assert client.post(
        f"/api/v1/direct-receipts/{cancelled['id']}/cancel",
        headers=headers,
        json={"reason": "Duplicate"},
    ).is_success

    report = client.get(
        "/api/v1/financial-statements/vat-report",
        headers=headers,
        params={"year": 2026, "month": 11},
    )
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["vat_charged_minor"] == 15_000
    assert body["output_vat_minor"] == 15_000
    assert body["sales_net_minor"] == 200_000
    assert [(g["label"], g["net_minor"], g["vat_minor"]) for g in body["output_groups"]] == [
        ("VAT (amount entered)", 200_000, 15_000)
    ]
    assert [(d["kind"], d["id"], d["number"], d["party_name"]) for d in body["documents"]] == [
        ("direct_receipt", with_vat["id"], "SCRAP-1", "Scrap buyer")
    ]

    pdf = client.get(
        "/api/v1/financial-statements/vat-report/pdf",
        headers=headers,
        params={"year": 2026, "month": 11},
    )
    assert pdf.status_code == 200, pdf.text
