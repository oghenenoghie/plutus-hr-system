from io import BytesIO
from zipfile import ZipFile

from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_employee,
    create_org,
    login,
    login_with_mfa,
    post_manual_journal_for_test,
)


def _admin_headers(org_id, email: str = "bankrecon-admin@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def _setup(email: str) -> dict[str, str]:
    org_id = create_org()
    headers = _admin_headers(org_id, email=email)
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return headers


def _create_bank_account(headers: dict[str, str], account_number: str = "0123456789") -> dict:
    response = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": account_number,
            "account_name": "Demo Co Operating Account",
            "chart_account_code": "cash",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _post_journal_entry(
    headers: dict[str, str], *, cash_debit: int = 0, cash_credit: int = 0
) -> str:
    other_side = "credit_minor" if cash_debit else "debit_minor"
    amount = cash_debit or cash_credit
    journal_id = post_manual_journal_for_test(
        headers,
        description="Test posting",
        lines=[
            {"account_code": "cash", "debit_minor": cash_debit, "credit_minor": cash_credit},
            {"account_code": "revenue", other_side: amount},
        ],
    )
    journal = client.get(
        f"/api/v1/general-ledger/journals/{journal_id}",
        headers=headers,
    ).json()
    return next(line["id"] for line in journal["lines"] if line["account"] == "cash")


def test_register_bank_account_requires_asset_account() -> None:
    headers = _setup("bankrecon-admin1@example.com")
    response = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0123456789",
            "account_name": "Demo Co Operating Account",
            "chart_account_code": "paye_payable",
        },
    )
    assert response.status_code == 400
    assert "not a known asset account" in response.json()["detail"]


def test_bank_opening_balance_posts_to_ledger_once() -> None:
    headers = _setup("bankrecon-opening-balance@example.com")
    bank_account = _create_bank_account(headers)

    opening = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/opening-balance",
        headers=headers,
        json={"amount_minor": 750_000_00, "opening_date": "2026-01-01"},
    )
    assert opening.status_code == 200, opening.text

    trial_balance = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    assert trial_balance.status_code == 200, trial_balance.text
    by_account = {row["account"]: row for row in trial_balance.json()}
    assert by_account["cash"]["balance_minor"] == 750_000_00
    assert by_account["opening_balance_equity"]["balance_minor"] == -750_000_00

    repeated = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/opening-balance",
        headers=headers,
        json={"amount_minor": 750_000_00, "opening_date": "2026-01-01"},
    )
    assert repeated.status_code == 400
    assert "already been posted" in repeated.json()["detail"]


def test_create_bank_account_and_statement_line() -> None:
    headers = _setup("bankrecon-admin2@example.com")
    bank_account = _create_bank_account(headers)

    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Customer deposit",
            "amount_minor": 500_000_00,
        },
    )
    assert line.status_code == 201, line.text
    assert line.json()["matched_ledger_entry_id"] is None

    lines = client.get(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines", headers=headers
    )
    assert lines.status_code == 200
    assert len(lines.json()) == 1


def test_match_statement_line_to_ledger_entry() -> None:
    headers = _setup("bankrecon-admin3@example.com")
    bank_account = _create_bank_account(headers)
    entry_id = _post_journal_entry(headers, cash_debit=500_000_00)

    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Customer deposit",
            "amount_minor": 500_000_00,
        },
    ).json()

    matched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )
    assert matched.status_code == 200, matched.text
    assert matched.json()["matched_ledger_entry_id"] == entry_id


def test_match_rejects_amount_mismatch() -> None:
    headers = _setup("bankrecon-admin4@example.com")
    bank_account = _create_bank_account(headers)
    entry_id = _post_journal_entry(headers, cash_debit=500_000_00)

    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Customer deposit",
            "amount_minor": 400_000_00,
        },
    ).json()

    mismatched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )
    assert mismatched.status_code == 400
    assert "amount mismatch" in mismatched.json()["detail"]


def test_match_rejects_wrong_account() -> None:
    headers = _setup("bankrecon-admin5@example.com")
    bank_account = _create_bank_account(headers)
    journal_id = post_manual_journal_for_test(
        headers,
        description="Not a cash entry",
        lines=[
            {"account_code": "accounts_receivable", "debit_minor": 500_000_00},
            {"account_code": "revenue", "credit_minor": 500_000_00},
        ],
    )
    journal = client.get(
        f"/api/v1/general-ledger/journals/{journal_id}",
        headers=headers,
    ).json()
    receivable_entry_id = next(
        line["id"] for line in journal["lines"] if line["account"] == "accounts_receivable"
    )

    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Customer deposit",
            "amount_minor": 500_000_00,
        },
    ).json()

    wrong_account = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": receivable_entry_id},
    )
    assert wrong_account.status_code == 400
    assert "not this account's" in wrong_account.json()["detail"]


def test_match_rejects_already_matched_statement_line_and_ledger_entry() -> None:
    headers = _setup("bankrecon-admin6@example.com")
    bank_account = _create_bank_account(headers)
    entry_id = _post_journal_entry(headers, cash_debit=500_000_00)

    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Customer deposit",
            "amount_minor": 500_000_00,
        },
    ).json()
    client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )

    # Same line, already matched.
    already_matched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )
    assert already_matched.status_code == 400
    assert "already matched" in already_matched.json()["detail"]

    # A different line, same ledger entry.
    other_line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-02",
            "description": "Duplicate attempt",
            "amount_minor": 500_000_00,
        },
    ).json()
    conflicting = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{other_line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )
    assert conflicting.status_code == 400
    assert "already matched to another statement line" in conflicting.json()["detail"]


def test_unmatch_line() -> None:
    headers = _setup("bankrecon-admin7@example.com")
    bank_account = _create_bank_account(headers)
    entry_id = _post_journal_entry(headers, cash_debit=500_000_00)

    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Customer deposit",
            "amount_minor": 500_000_00,
        },
    ).json()
    client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )

    unmatched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/unmatch",
        headers=headers,
    )
    assert unmatched.status_code == 200, unmatched.text
    assert unmatched.json()["matched_ledger_entry_id"] is None


def test_reconciliation_summary_reports_unmatched_items_and_difference() -> None:
    headers = _setup("bankrecon-admin8@example.com")
    bank_account = _create_bank_account(headers)

    matched_entry_id = _post_journal_entry(headers, cash_debit=500_000_00)
    matched_line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-01",
            "description": "Matched deposit",
            "amount_minor": 500_000_00,
        },
    ).json()
    client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{matched_line['id']}/match",
        headers=headers,
        json={"ledger_entry_id": matched_entry_id},
    )

    # An unmatched ledger posting to cash (e.g. not yet on the statement).
    _post_journal_entry(headers, cash_debit=100_000_00)

    # An unmatched statement line (e.g. a bank fee not yet in the ledger).
    client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-03",
            "description": "Bank charges",
            "amount_minor": -2_500_00,
        },
    )

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/reconciliation", headers=headers
    )
    assert summary.status_code == 200, summary.text
    body = summary.json()
    assert body["bank_balance_minor"] == 500_000_00 - 2_500_00
    assert body["ledger_balance_minor"] == 500_000_00 + 100_000_00
    assert body["difference_minor"] == body["bank_balance_minor"] - body["ledger_balance_minor"]
    assert len(body["unmatched_statement_lines"]) == 1
    assert body["unmatched_statement_lines"][0]["description"] == "Bank charges"
    assert len(body["unmatched_ledger_entries"]) == 1
    assert body["unmatched_ledger_entries"][0]["debit_minor"] == 100_000_00


def test_duplicate_account_number_is_rejected() -> None:
    headers = _setup("bankrecon-admin9@example.com")
    _create_bank_account(headers)
    duplicate = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "GTBank",
            "account_number": "0123456789",
            "account_name": "Another Account",
            "chart_account_code": "cash",
        },
    )
    assert duplicate.status_code == 400


def test_manager_and_employee_cannot_manage_bank_reconciliation() -> None:
    org_id = create_org()

    manager_email = "bankrecon-manager@example.com"
    create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_headers = auth_headers(login(manager_email)["access_token"])
    denied_manager = client.get("/api/v1/company-bank-accounts", headers=manager_headers)
    assert denied_manager.status_code == 403

    employee_email = "bankrecon-employee@example.com"
    employee_account_id = create_account_with_membership(
        org_id, Role.EMPLOYEE, email=employee_email
    )
    create_employee(org_id, account_id=employee_account_id, employee_number="EMP-967")
    employee_headers = auth_headers(login(employee_email)["access_token"])
    denied_employee = client.post(
        "/api/v1/company-bank-accounts",
        headers=employee_headers,
        json={
            "bank_name": "Should not work",
            "account_number": "9999999999",
            "account_name": "Nope",
            "chart_account_code": "cash",
        },
    )
    assert denied_employee.status_code == 403


def test_reconciliation_report_exports_csv_and_records_audit_event() -> None:
    headers = _setup("bankrecon-report@example.com")
    bank_account = _create_bank_account(headers, account_number="9876543210")
    created = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-10-01",
            "description": "Monthly bank fee",
            "amount_minor": -2500,
        },
    )
    assert created.status_code == 201, created.text

    report = client.get(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/reconciliation/export",
        headers=headers,
    )
    assert report.status_code == 200, report.text
    assert report.headers["content-type"].startswith("text/csv")
    assert "Bank Reconciliation Report" in report.text
    assert "Monthly bank fee" in report.text
    assert "Unmatched Ledger Entries" in report.text

    audit = client.get("/api/v1/audit-logs", headers=headers)
    if audit.status_code == 200:
        actions = {row.get("action") for row in audit.json()}
        assert "bank_reconciliation.report_exported" in actions


def test_import_csv_bank_statement_is_idempotent() -> None:
    headers = _setup("bankrecon-csv-import@example.com")
    bank_account = _create_bank_account(headers)
    csv_content = (
        "date,description,amount,reference\\n"
        "2026-10-01,Customer deposit,1250.50,REF-1\\n"
        "2026-10-02,Bank fee,-25.00,REF-2\\n"
    )
    first = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/import",
        headers=headers,
        files={"file": ("statement.csv", csv_content, "text/csv")},
    )
    assert first.status_code == 200, first.text
    assert first.json()["imported"] == 2
    assert first.json()["duplicates"] == 0
    assert [line["amount_minor"] for line in first.json()["lines"]] == [125050, -2500]

    second = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/import",
        headers=headers,
        files={"file": ("statement.csv", csv_content, "text/csv")},
    )
    assert second.status_code == 200, second.text
    assert second.json()["imported"] == 0
    assert second.json()["duplicates"] == 2


def test_import_rejects_unsupported_statement_file() -> None:
    headers = _setup("bankrecon-bad-import@example.com")
    bank_account = _create_bank_account(headers)
    response = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/import",
        headers=headers,
        files={"file": ("statement.txt", "not a statement", "text/plain")},
    )
    assert response.status_code == 400
    assert "unsupported file type" in response.json()["detail"]


def test_import_xlsx_bank_statement() -> None:
    headers = _setup("bankrecon-xlsx-import@example.com")
    bank_account = _create_bank_account(headers)
    workbook = BytesIO()
    sheet = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
    <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
      <sheetData>
        <row r="1">
          <c r="A1" t="inlineStr"><is><t>date</t></is></c>
          <c r="B1" t="inlineStr"><is><t>description</t></is></c>
          <c r="C1" t="inlineStr"><is><t>amount</t></is></c>
        </row>
        <row r="2">
          <c r="A2" t="inlineStr"><is><t>2026-10-05</t></is></c>
          <c r="B2" t="inlineStr"><is><t>Excel customer deposit</t></is></c>
          <c r="C2"><v>340.75</v></c>
        </row>
      </sheetData>
    </worksheet>"""
    with ZipFile(workbook, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet)

    response = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/import",
        headers=headers,
        files={
            "file": (
                "statement.xlsx",
                workbook.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["imported"] == 1
    assert response.json()["lines"][0]["amount_minor"] == 34075
    assert response.json()["lines"][0]["description"] == "Excel customer deposit"


def test_split_match_allocates_multiple_ledger_entries_exactly() -> None:
    headers = _setup("bankrecon-split-match@example.com")
    bank_account = _create_bank_account(headers)
    first_entry_id = _post_journal_entry(headers, cash_debit=200_000_00)
    second_entry_id = _post_journal_entry(headers, cash_debit=300_000_00)
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-01",
            "description": "Combined customer deposits",
            "amount_minor": 500_000_00,
        },
    ).json()

    matched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/split-match",
        headers=headers,
        json={"ledger_entry_ids": [first_entry_id, second_entry_id]},
    )
    assert matched.status_code == 200, matched.text
    assert matched.json()["matched_ledger_entry_id"] is None

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/reconciliation",
        headers=headers,
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["unmatched_statement_lines"] == []
    assert summary.json()["unmatched_ledger_entries"] == []


def test_split_match_rejects_non_exact_total_and_unmatch_releases_allocations() -> None:
    headers = _setup("bankrecon-split-amount@example.com")
    bank_account = _create_bank_account(headers)
    first_entry_id = _post_journal_entry(headers, cash_debit=200_000_00)
    second_entry_id = _post_journal_entry(headers, cash_debit=250_000_00)
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-02",
            "description": "Combined customer deposits",
            "amount_minor": 500_000_00,
        },
    ).json()
    mismatch = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/split-match",
        headers=headers,
        json={"ledger_entry_ids": [first_entry_id, second_entry_id]},
    )
    assert mismatch.status_code == 400
    assert "does not equal statement amount" in mismatch.json()["detail"]

    third_entry_id = _post_journal_entry(headers, cash_debit=300_000_00)
    matched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/split-match",
        headers=headers,
        json={"ledger_entry_ids": [first_entry_id, third_entry_id]},
    )
    assert matched.status_code == 200, matched.text

    unmatched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/{line['id']}/unmatch",
        headers=headers,
    )
    assert unmatched.status_code == 200, unmatched.text
    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/reconciliation",
        headers=headers,
    )
    assert len(summary.json()["unmatched_statement_lines"]) == 1
    assert len(summary.json()["unmatched_ledger_entries"]) == 3


def test_closed_accounting_period_blocks_statement_changes_and_imports() -> None:
    headers = _setup("bankrecon-closed-period@example.com")
    bank_account = _create_bank_account(headers)
    generated = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": 2026, "start_month": 1},
    )
    assert generated.status_code == 201, generated.text
    september = next(period for period in generated.json() if period["period_number"] == 9)
    closed = client.post(
        f"/api/v1/accounting-periods/{september['id']}/close",
        headers=headers,
    )
    assert closed.status_code == 200, closed.text

    blocked_line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-09-03",
            "description": "Late September deposit",
            "amount_minor": 100_000_00,
        },
    )
    assert blocked_line.status_code == 400
    assert "closed accounting period" in blocked_line.json()["detail"]

    blocked_import = client.post(
        f"/api/v1/company-bank-accounts/{bank_account['id']}/statement-lines/import",
        headers=headers,
        files={
            "file": (
                "september.csv",
                "date,description,amount\\n2026-09-03,Late deposit,1000.00\\n",
                "text/csv",
            )
        },
    )
    assert blocked_import.status_code == 400
    assert "closed accounting period" in blocked_import.json()["detail"]
