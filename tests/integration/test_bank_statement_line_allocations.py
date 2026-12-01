from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
    post_manual_journal_for_test,
)


def _headers(email: str) -> dict[str, str]:
    org_id = create_org()
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return headers


def _bank_account(headers: dict[str, str]) -> dict:
    response = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Test Bank",
            "account_number": "9988776655",
            "account_name": "Split Reconciliation",
            "chart_account_code": "cash",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _cash_debit(headers: dict[str, str], amount: int) -> str:
    journal_id = post_manual_journal_for_test(
        headers,
        description="Split reconciliation fixture",
        lines=[
            {"account_code": "cash", "debit_minor": amount, "credit_minor": 0},
            {"account_code": "revenue", "debit_minor": 0, "credit_minor": amount},
        ],
    )
    journal = client.get(f"/api/v1/general-ledger/journals/{journal_id}", headers=headers)
    assert journal.status_code == 200, journal.text
    return next(line["id"] for line in journal.json()["lines"] if line["account"] == "cash")


def test_split_allocation_matches_one_statement_line_to_two_ledger_entries() -> None:
    headers = _headers("split-allocations@example.com")
    bank = _bank_account(headers)
    first = _cash_debit(headers, 300_00)
    second = _cash_debit(headers, 200_00)
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-10-15",
            "description": "Combined customer deposits",
            "amount_minor": 500_00,
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]

    allocated = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line_id}/allocate",
        headers=headers,
        json={
            "allocations": [
                {"ledger_entry_id": first, "allocated_minor": 300_00},
                {"ledger_entry_id": second, "allocated_minor": 200_00},
            ]
        },
    )
    assert allocated.status_code == 200, allocated.text
    assert allocated.json()["matched_ledger_entry_id"] is None

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation", headers=headers
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["unmatched_statement_lines"] == []
    unmatched_cash_ids = {row["id"] for row in summary.json()["unmatched_ledger_entries"]}
    assert first not in unmatched_cash_ids
    assert second not in unmatched_cash_ids


def test_split_allocation_rejects_inexact_total_without_partial_writes() -> None:
    headers = _headers("split-allocations-mismatch@example.com")
    bank = _bank_account(headers)
    first = _cash_debit(headers, 300_00)
    second = _cash_debit(headers, 200_00)
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-10-15",
            "description": "Incorrect allocation total",
            "amount_minor": 500_00,
        },
    ).json()

    rejected = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line['id']}/allocate",
        headers=headers,
        json={
            "allocations": [
                {"ledger_entry_id": first, "allocated_minor": 300_00},
                {"ledger_entry_id": second, "allocated_minor": 199_00},
            ]
        },
    )
    assert rejected.status_code == 400
    assert "add up exactly" in rejected.json()["detail"]

    retry = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line['id']}/allocate",
        headers=headers,
        json={
            "allocations": [
                {"ledger_entry_id": first, "allocated_minor": 300_00},
                {"ledger_entry_id": second, "allocated_minor": 200_00},
            ]
        },
    )
    assert retry.status_code == 200, retry.text


def test_unmatch_removes_all_split_allocations() -> None:
    headers = _headers("split-allocations-unmatch@example.com")
    bank = _bank_account(headers)
    first = _cash_debit(headers, 300_00)
    second = _cash_debit(headers, 200_00)
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-10-15",
            "description": "Reversible split allocation",
            "amount_minor": 500_00,
        },
    ).json()
    allocated = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line['id']}/allocate",
        headers=headers,
        json={
            "allocations": [
                {"ledger_entry_id": first, "allocated_minor": 300_00},
                {"ledger_entry_id": second, "allocated_minor": 200_00},
            ]
        },
    )
    assert allocated.status_code == 200, allocated.text

    unmatched = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line['id']}/unmatch",
        headers=headers,
    )
    assert unmatched.status_code == 200, unmatched.text
    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation", headers=headers
    )
    assert len(summary.json()["unmatched_statement_lines"]) == 1
    unmatched_ids = {row["id"] for row in summary.json()["unmatched_ledger_entries"]}
    assert first in unmatched_ids
    assert second in unmatched_ids


def test_reconciliation_session_requires_matching_and_locks_completed_period() -> None:
    headers = _headers("reconciliation-session-lock@example.com")
    bank = _bank_account(headers)
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-10-15",
            "description": "Statement deposit",
            "amount_minor": 100_00,
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]

    created = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions",
        headers=headers,
        json={
            "statement_start_date": "2026-10-01",
            "statement_end_date": "2026-10-31",
            "opening_balance_minor": 1_000_00,
            "closing_balance_minor": 1_100_00,
        },
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]

    blocked = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert blocked.status_code == 400
    assert "remain unmatched" in blocked.json()["detail"]

    ledger_entry_id = _cash_debit(headers, 100_00)
    matched = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line_id}/match",
        headers=headers,
        json={"ledger_entry_id": ledger_entry_id},
    )
    assert matched.status_code == 200, matched.text

    completed = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert completed.json()["completed_at"] is not None

    new_line = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-10-20",
            "description": "Late statement line",
            "amount_minor": 50_00,
        },
    )
    assert new_line.status_code == 400
    assert "locked" in new_line.json()["detail"]

    unmatch = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/{line_id}/unmatch",
        headers=headers,
    )
    assert unmatch.status_code == 400
    assert "locked" in unmatch.json()["detail"]

    imported = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/statement-lines/import",
        headers=headers,
        files={
            "file": (
                "locked.csv",
                "date,description,amount\\n2026-10-21,Imported after close,1.00",
                "text/csv",
            )
        },
    )
    assert imported.status_code == 400
    assert "locked" in imported.json()["detail"]


def test_reconciliation_session_checks_balances_and_prevents_overlapping_periods() -> None:
    headers = _headers("reconciliation-session-balance@example.com")
    bank = _bank_account(headers)
    created = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions",
        headers=headers,
        json={
            "statement_start_date": "2026-11-01",
            "statement_end_date": "2026-11-30",
            "opening_balance_minor": 5_000_00,
            "closing_balance_minor": 6_000_00,
        },
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]

    overlap = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions",
        headers=headers,
        json={
            "statement_start_date": "2026-11-15",
            "statement_end_date": "2026-12-15",
            "opening_balance_minor": 6_000_00,
            "closing_balance_minor": 7_000_00,
        },
    )
    assert overlap.status_code == 400
    assert "already covers" in overlap.json()["detail"]

    invalid_balance = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert invalid_balance.status_code == 400
    assert "closing balance mismatch" in invalid_balance.json()["detail"]


def test_reconciliation_adjustment_posts_and_can_only_be_reversed_once() -> None:
    headers = _headers("reconciliation-adjustment-reversal@example.com")
    bank = _bank_account(headers)
    created = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions",
        headers=headers,
        json={
            "statement_start_date": "2026-10-01",
            "statement_end_date": "2026-10-31",
            "opening_balance_minor": 1_000_00,
            "closing_balance_minor": 1_000_00,
        },
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]

    adjustment = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/adjustments",
        headers=headers,
        json={
            "statement_date": "2026-10-15",
            "amount_minor": 100_00,
            "offset_account_code": "revenue",
            "reason": "Bank interest credited in statement",
        },
    )
    assert adjustment.status_code == 201, adjustment.text
    adjustment_id = adjustment.json()["id"]
    assert adjustment.json()["journal_entry_id"]

    reversal = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/adjustments/{adjustment_id}/reverse",
        headers=headers,
        json={
            "reversal_date": "2026-10-16",
            "reason": "Interest entry was duplicated by the bank",
        },
    )
    assert reversal.status_code == 200, reversal.text
    assert reversal.json()["reversal_journal_entry_id"]

    duplicate_reversal = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/adjustments/{adjustment_id}/reverse",
        headers=headers,
        json={
            "reversal_date": "2026-10-17",
            "reason": "Attempted second reversal",
        },
    )
    assert duplicate_reversal.status_code == 400
    assert "already been reversed" in duplicate_reversal.json()["detail"]

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation", headers=headers
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["unmatched_statement_lines"] == []
    assert summary.json()["unmatched_ledger_entries"] == []

    completed = client.post(
        f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
