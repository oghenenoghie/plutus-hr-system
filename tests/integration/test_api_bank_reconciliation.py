"""The old ledger-account reconciliation is frozen (audit Phase 8, A16): its
write routes refuse with 410 and point to the company-bank-account
reconciliation; its read routes keep the recorded lines visible."""

import uuid
from datetime import UTC, date, datetime

from app.core.db import tenant_session
from app.models import Role
from app.models.ledger_statement_line import LedgerStatementLine
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
    login_with_mfa,
)


def _admin_headers(org_id: uuid.UUID, email: str) -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def _paid_bill_cash_entry_id(headers: dict[str, str], bill_number: str) -> str:
    """Pays a 250,000 bill from cash and returns the cash ledger line's id."""
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    vendor_id = client.post(
        "/api/v1/vendors", headers=headers, json={"name": f"Vendor {bill_number}"}
    ).json()["id"]
    bill = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": bill_number,
            "bill_date": "2026-02-01",
            "due_date": "2026-02-28",
            "expense_account_code": "contractor_expense",
            "amount_minor": 250_000_00,
        },
    ).json()
    client.post(f"/api/v1/bills/{bill['id']}/approve", headers=headers)
    client.post(f"/api/v1/bills/{bill['id']}/pay", headers=headers)
    entries = client.get(
        "/api/v1/general-ledger/entries", headers=headers, params={"account": "cash"}
    ).json()
    assert len(entries) == 1
    return str(entries[0]["id"])


def _seed_old_lines(org_id: uuid.UUID, *lines: LedgerStatementLine) -> list[str]:
    """Rows recorded before the freeze. The API can no longer create them."""
    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        for line in lines:
            line.org_id = org_id
            db.add(line)
        db.flush()
        return [str(line.id) for line in lines]


def _line(
    account_code: str,
    transaction_date: date,
    amount_minor: int,
    description: str,
    matched_ledger_entry_id: str | None = None,
) -> LedgerStatementLine:
    return LedgerStatementLine(
        account_code=account_code,
        transaction_date=transaction_date,
        description=description,
        amount_minor=amount_minor,
        matched_ledger_entry_id=uuid.UUID(matched_ledger_entry_id)
        if matched_ledger_entry_id
        else None,
        matched_at=datetime(2026, 2, 6, tzinfo=UTC) if matched_ledger_entry_id else None,
    )


def test_write_routes_are_refused_and_point_to_bank_account_reconciliation() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "frozen-recon-writes@example.com")
    entry_id = _paid_bill_cash_entry_id(headers, "FROZEN-1")
    [line_id] = _seed_old_lines(
        org_id, _line("cash", date(2026, 2, 5), -250_000_00, "Payment to vendor")
    )

    attempts = [
        client.post(
            "/api/v1/bank-reconciliation/statement-lines",
            headers=headers,
            json={
                "account_code": "cash",
                "lines": [
                    {
                        "transaction_date": "2026-02-07",
                        "description": "New deposit",
                        "amount_minor": 10_000_00,
                    }
                ],
            },
        ),
        client.post(
            "/api/v1/bank-reconciliation/auto-match",
            headers=headers,
            params={"account_code": "cash"},
        ),
        client.post(
            f"/api/v1/bank-reconciliation/statement-lines/{line_id}/match",
            headers=headers,
            json={"ledger_entry_id": entry_id},
        ),
        client.post(
            f"/api/v1/bank-reconciliation/statement-lines/{line_id}/unmatch", headers=headers
        ),
    ]
    for response in attempts:
        assert response.status_code == 410, response.text
        assert "/api/v1/company-bank-accounts/" in response.json()["detail"]

    # Nothing changed: still one line, still unmatched, and no audit events.
    lines = client.get("/api/v1/bank-reconciliation/statement-lines", headers=headers).json()
    assert [(line["id"], line["matched_ledger_entry_id"]) for line in lines] == [(line_id, None)]
    audit = client.get(
        "/api/v1/audit-log", headers=headers, params={"entity_type": "ledger_statement_line"}
    )
    assert audit.status_code == 200, audit.text
    assert audit.json() == []


def test_recorded_lines_stay_visible_with_unmatched_totals_per_account() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "frozen-recon-history@example.com")
    entry_id = _paid_bill_cash_entry_id(headers, "FROZEN-2")
    matched_id, deposit_id, fee_id, other_id = _seed_old_lines(
        org_id,
        _line("cash", date(2026, 2, 5), -250_000_00, "Payment to vendor", entry_id),
        _line("cash", date(2026, 2, 9), 40_000_00, "Unidentified deposit"),
        _line("cash", date(2026, 2, 3), -1_500_00, "Bank charge"),
        _line("petty_cash", date(2026, 1, 15), -2_000_00, "Stationery"),
    )

    history = client.get("/api/v1/bank-reconciliation/history", headers=headers)
    assert history.status_code == 200, history.text
    body = history.json()
    assert body["frozen"] is True
    assert "/api/v1/company-bank-accounts/" in body["notice"]
    assert body["accounts"] == [
        {
            "account_code": "cash",
            "line_count": 3,
            "matched_count": 1,
            "unmatched_count": 2,
            "unmatched_amount_minor": 38_500_00,
            "first_transaction_date": "2026-02-03",
            "last_transaction_date": "2026-02-09",
        },
        {
            "account_code": "petty_cash",
            "line_count": 1,
            "matched_count": 0,
            "unmatched_count": 1,
            "unmatched_amount_minor": -2_000_00,
            "first_transaction_date": "2026-01-15",
            "last_transaction_date": "2026-01-15",
        },
    ]

    every_line = client.get("/api/v1/bank-reconciliation/statement-lines", headers=headers)
    assert every_line.status_code == 200, every_line.text
    assert [line["id"] for line in every_line.json()] == [fee_id, matched_id, deposit_id, other_id]
    matched_line = every_line.json()[1]
    assert matched_line["matched_ledger_entry_id"] == entry_id
    assert matched_line["matched_at"] is not None

    unmatched_cash = client.get(
        "/api/v1/bank-reconciliation/statement-lines",
        headers=headers,
        params={"account_code": "cash", "unmatched_only": "true"},
    )
    assert [line["id"] for line in unmatched_cash.json()] == [fee_id, deposit_id]

    status = client.get(
        "/api/v1/bank-reconciliation/status", headers=headers, params={"account_code": "cash"}
    )
    assert status.status_code == 200, status.text
    assert [line["id"] for line in status.json()["unmatched_statement_lines"]] == [
        fee_id,
        deposit_id,
    ]


def test_an_org_with_no_old_lines_has_empty_history() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "frozen-recon-empty@example.com")

    history = client.get("/api/v1/bank-reconciliation/history", headers=headers)
    assert history.status_code == 200, history.text
    assert history.json()["accounts"] == []
    assert client.get("/api/v1/bank-reconciliation/statement-lines", headers=headers).json() == []


def test_the_bank_account_reconciliation_still_matches_after_the_freeze() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "frozen-recon-newflow@example.com")
    entry_id = _paid_bill_cash_entry_id(headers, "FROZEN-3")
    # The same withdrawal was entered in the old reconciliation but never matched.
    _seed_old_lines(org_id, _line("cash", date(2026, 2, 5), -250_000_00, "Payment to vendor"))

    bank_account = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Frozen Bank",
            "account_number": "0123456789",
            "account_name": "Operating",
            "chart_account_code": "cash",
        },
    )
    assert bank_account.status_code == 201, bank_account.text
    bank_account_id = bank_account.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_account_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-02-05",
            "description": "Payment to vendor",
            "amount_minor": -250_000_00,
        },
    )
    assert line.status_code == 201, line.text

    matched = client.post(
        f"/api/v1/company-bank-accounts/{bank_account_id}/statement-lines/{line.json()['id']}/match",
        headers=headers,
        json={"ledger_entry_id": entry_id},
    )
    assert matched.status_code == 200, matched.text
    assert matched.json()["matched_ledger_entry_id"] == entry_id


def test_roles_without_reconciliation_access_cannot_read_or_write() -> None:
    org_id = create_org()
    email = "frozen-recon-manager@example.com"
    create_account_with_membership(org_id, Role.MANAGER, email=email)
    headers = auth_headers(login(email)["access_token"])

    for response in (
        client.get("/api/v1/bank-reconciliation/history", headers=headers),
        client.get("/api/v1/bank-reconciliation/statement-lines", headers=headers),
        client.get(
            "/api/v1/bank-reconciliation/status", headers=headers, params={"account_code": "cash"}
        ),
        client.post("/api/v1/bank-reconciliation/auto-match", headers=headers),
    ):
        assert response.status_code == 403, response.text
