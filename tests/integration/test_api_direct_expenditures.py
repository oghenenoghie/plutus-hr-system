import uuid

from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
)


def _headers() -> dict[str, str]:
    org_id = create_org()
    email = f"direct-expenditure-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=email)
    headers = auth_headers(login(email)["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return headers


def _account_id(headers: dict[str, str], code: str) -> str:
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers)
    assert accounts.status_code == 200, accounts.text
    return next(row["id"] for row in accounts.json() if row["code"] == code)


def test_direct_cash_expenditure_posts_balanced_journal_and_is_listed() -> None:
    headers = _headers()
    response = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": _account_id(headers, "payroll_expense_gross"),
            "payment_method": "cash",
            "category": "Office supplies",
            "description": "Printer paper and toner",
            "payee": "Office Mart",
            "reference": "REC-1001",
            "amount_minor": 125_000,
            "expenditure_date": "2026-12-01",
        },
    )
    assert response.status_code == 201, response.text
    expenditure = response.json()
    assert expenditure["payment_method"] == "cash"
    assert expenditure["payment_account_code"] == "cash"

    entries = client.get(
        "/api/v1/general-ledger/entries",
        headers=headers,
        params={"account": "cash"},
    )
    assert entries.status_code == 200, entries.text
    matching = next(
        row for row in entries.json() if row["description"].startswith("Direct expenditure:")
    )
    journal = client.get(
        f"/api/v1/general-ledger/journals/{matching['journal_entry_id']}",
        headers=headers,
    )
    assert journal.status_code == 200, journal.text
    assert str(journal.json()["source_id"]) == expenditure["id"]
    assert journal.json()["source_event"] == "direct_expenditure.paid"
    lines = journal.json()["lines"]
    assert sum(line["debit_minor"] for line in lines) == 125_000
    assert sum(line["credit_minor"] for line in lines) == 125_000
    assert {line["account"] for line in lines} == {"payroll_expense_gross", "cash"}

    listed = client.get("/api/v1/direct-expenditures", headers=headers)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [expenditure["id"]]


def test_direct_bank_expenditure_credits_selected_company_bank_account() -> None:
    headers = _headers()
    bank_ledger = client.post(
        "/api/v1/chart-of-accounts",
        headers=headers,
        json={"code": "operating_bank", "name": "Operating Bank", "type": "asset"},
    )
    assert bank_ledger.status_code == 201, bank_ledger.text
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

    response = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": _account_id(headers, "payroll_expense_gross"),
            "payment_method": "bank",
            "bank_account_id": bank.json()["id"],
            "category": "Utilities",
            "description": "December electricity",
            "amount_minor": 240_000,
            "expenditure_date": "2026-12-01",
        },
    )
    assert response.status_code == 201, response.text
    expenditure = response.json()
    assert expenditure["bank_account_id"] == bank.json()["id"]
    assert expenditure["payment_account_code"] == "operating_bank"

    entries = client.get(
        "/api/v1/general-ledger/entries",
        headers=headers,
        params={"account": "operating_bank"},
    )
    assert entries.status_code == 200, entries.text
    matching = next(
        row for row in entries.json() if row["description"].startswith("Direct expenditure:")
    )
    journal = client.get(
        f"/api/v1/general-ledger/journals/{matching['journal_entry_id']}",
        headers=headers,
    )
    assert journal.status_code == 200, journal.text
    assert str(journal.json()["source_id"]) == expenditure["id"]
    by_account = {line["account"]: line for line in journal.json()["lines"]}
    assert by_account["payroll_expense_gross"]["debit_minor"] == 240_000
    assert by_account["operating_bank"]["credit_minor"] == 240_000


def test_direct_expenditure_rejects_non_expense_account_and_invalid_bank() -> None:
    headers = _headers()
    invalid_account = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": _account_id(headers, "cash"),
            "payment_method": "cash",
            "category": "Test",
            "description": "Should be rejected",
            "amount_minor": 100,
            "expenditure_date": "2026-12-01",
        },
    )
    assert invalid_account.status_code == 400
    assert "expense account" in invalid_account.json()["detail"]

    missing_bank = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": _account_id(headers, "payroll_expense_gross"),
            "payment_method": "bank",
            "category": "Test",
            "description": "Missing bank selection",
            "amount_minor": 100,
            "expenditure_date": "2026-12-01",
        },
    )
    assert missing_bank.status_code == 422


def test_direct_expenditure_is_restricted_to_accounting_roles() -> None:
    org_id = create_org()
    email = f"direct-expenditure-employee-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    headers = auth_headers(login(email)["access_token"])
    denied = client.get("/api/v1/direct-expenditures", headers=headers)
    assert denied.status_code == 403

def test_direct_expenditure_uses_catalogue_category_and_enforces_account_mapping() -> None:
    headers = _headers()
    expense_id = _account_id(headers, "payroll_expense_gross")
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers).json()
    category = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "expenditure",
            "code": "OFFICE_SUPPLIES",
            "name": "Office supplies",
            "chart_account_id": expense_id,
        },
    )
    assert category.status_code == 201, category.text

    created = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": expense_id,
            "accounting_category_id": category.json()["id"],
            "payment_method": "cash",
            "category": "legacy label",
            "description": "Printer paper and toner",
            "amount_minor": 12_500,
            "expenditure_date": "2026-12-01",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["accounting_category_id"] == category.json()["id"]
    assert created.json()["category"] == "Office supplies"

    other_expense_id = next(
        row["id"] for row in accounts if row["code"] == "contractor_expense"
    )
    mismatch = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": other_expense_id,
            "accounting_category_id": category.json()["id"],
            "payment_method": "cash",
            "category": "Office supplies",
            "description": "Wrong mapped account",
            "amount_minor": 12_500,
            "expenditure_date": "2026-12-01",
        },
    )
    assert mismatch.status_code == 400
    assert "match" in mismatch.json()["detail"]

