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


def _headers_pair() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    org_id = create_org()
    maker_email = f"direct-expenditure-maker-{uuid.uuid4()}@example.com"
    checker_email = f"direct-expenditure-checker-{uuid.uuid4()}@example.com"
    final_email = f"direct-expenditure-final-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=maker_email)
    create_account_with_membership(org_id, Role.ADMIN, email=checker_email)
    create_account_with_membership(org_id, Role.PAYROLL_MANAGER, email=final_email)
    maker = auth_headers(login(maker_email)["access_token"])
    checker = auth_headers(login(checker_email)["access_token"])
    final_approver = auth_headers(login(final_email)["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=maker)
    assert seeded.status_code == 200, seeded.text
    return maker, checker, final_approver


def _account_id(headers: dict[str, str], code: str) -> str:
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers)
    assert accounts.status_code == 200, accounts.text
    return next(row["id"] for row in accounts.json() if row["code"] == code)


def test_direct_cash_expenditure_posts_balanced_journal_and_is_listed() -> None:
    headers, checker_headers, _ = _headers_pair()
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
    assert expenditure["status"] == "pending_approval"

    # Submission must not touch the ledger, and the maker cannot self-approve.
    entries_before = client.get(
        "/api/v1/general-ledger/entries",
        headers=headers,
        params={"account": "cash"},
    )
    assert entries_before.status_code == 200, entries_before.text
    assert not any(
        row["description"].startswith("Direct expenditure:") for row in entries_before.json()
    )
    self_approval = client.post(
        f"/api/v1/direct-expenditures/{expenditure['id']}/approve", headers=headers
    )
    assert self_approval.status_code == 403, self_approval.text
    approved = client.post(
        f"/api/v1/direct-expenditures/{expenditure['id']}/approve", headers=checker_headers
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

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
    headers, checker_headers, final_headers = _headers_pair()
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
    assert expenditure["status"] == "pending_approval"

    configured = client.put(
        "/api/v1/approval-workflow-steps/direct_expenditure",
        headers=headers,
        json=[
            {"eligibility_type": "role", "eligible_role": "admin"},
            {"eligibility_type": "role", "eligible_role": "payroll_manager"},
        ],
    )
    assert configured.status_code == 200, configured.text
    maker_self_approval = client.post(
        f"/api/v1/direct-expenditures/{expenditure['id']}/approve",
        headers=headers,
    )
    assert maker_self_approval.status_code == 403, maker_self_approval.text
    first_step = client.post(
        f"/api/v1/direct-expenditures/{expenditure['id']}/approve",
        headers=checker_headers,
    )
    assert first_step.status_code == 200, first_step.text
    assert first_step.json()["status"] == "pending_approval"
    no_journal_yet = client.get(
        "/api/v1/general-ledger/entries",
        headers=headers,
        params={"account": "operating_bank"},
    )
    assert no_journal_yet.status_code == 200, no_journal_yet.text
    assert not any(
        row["description"].startswith("Direct expenditure:") for row in no_journal_yet.json()
    )

    final_step = client.post(
        f"/api/v1/direct-expenditures/{expenditure['id']}/approve",
        headers=final_headers,
    )
    assert final_step.status_code == 200, final_step.text
    assert final_step.json()["status"] == "approved"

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


def test_direct_expenditure_uses_active_expenditure_category_mapping() -> None:
    headers, checker_headers, _ = _headers_pair()
    expense_account_id = _account_id(headers, "payroll_expense_gross")
    category_response = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "expenditure",
            "code": "EXP-001",
            "name": "Office supplies",
            "chart_account_id": expense_account_id,
        },
    )
    assert category_response.status_code == 201, category_response.text
    category = category_response.json()

    response = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": expense_account_id,
            "accounting_category_id": category["id"],
            "payment_method": "cash",
            "category": category["name"],
            "description": "Printer paper and toner",
            "amount_minor": 125_000,
            "expenditure_date": "2026-12-01",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["accounting_category_id"] == category["id"]

    deactivated = client.patch(
        f"/api/v1/accounting-categories/{category['id']}",
        headers=headers,
        json={"is_active": False},
    )
    assert deactivated.status_code == 200, deactivated.text
    approval_blocked = client.post(
        f"/api/v1/direct-expenditures/{response.json()['id']}/approve",
        headers=checker_headers,
    )
    assert approval_blocked.status_code == 400, approval_blocked.text
    assert "active expenditure category" in approval_blocked.json()["detail"]
    still_pending = client.get("/api/v1/direct-expenditures", headers=headers)
    assert still_pending.status_code == 200, still_pending.text
    pending_row = next(row for row in still_pending.json() if row["id"] == response.json()["id"])
    assert pending_row["status"] == "pending_approval"
    rejected = client.post(
        "/api/v1/direct-expenditures",
        headers=headers,
        json={
            "expense_account_id": expense_account_id,
            "accounting_category_id": category["id"],
            "payment_method": "cash",
            "category": category["name"],
            "description": "Should not post against an inactive category",
            "amount_minor": 100,
            "expenditure_date": "2026-12-01",
        },
    )
    assert rejected.status_code == 400
    assert "active expenditure category" in rejected.json()["detail"]


def test_rejected_direct_expenditure_never_posts_a_journal() -> None:
    maker_headers, checker_headers, _ = _headers_pair()
    response = client.post(
        "/api/v1/direct-expenditures",
        headers=maker_headers,
        json={
            "expense_account_id": _account_id(maker_headers, "payroll_expense_gross"),
            "payment_method": "cash",
            "category": "Office supplies",
            "description": "Rejected office supplies",
            "amount_minor": 45_000,
            "expenditure_date": "2026-12-02",
        },
    )
    assert response.status_code == 201, response.text
    expenditure = response.json()
    rejected = client.post(
        f"/api/v1/direct-expenditures/{expenditure['id']}/reject",
        headers=checker_headers,
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"

    entries = client.get(
        "/api/v1/general-ledger/entries",
        headers=maker_headers,
        params={"account": "cash"},
    )
    assert entries.status_code == 200, entries.text
    assert not any(row["description"].startswith("Direct expenditure:") for row in entries.json())
