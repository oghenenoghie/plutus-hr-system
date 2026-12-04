import base64
import re
import uuid
import zlib
from typing import Any

import pytest

from app.core.db import tenant_session
from app.core.security import decode_token
from app.domain.accounting.posting_rules import PostingLine
from app.models import Role
from app.models.journal_entry import JournalSourceType
from app.services.posting import post_journal, today_lagos
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_department,
    create_org,
    login,
    login_with_mfa,
)


def _admin_headers(org_id, email: str = "finpdf-admin@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def test_download_balance_sheet_pdf() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id)
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)

    response = client.get("/api/v1/financial-statements/balance-sheet/pdf", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")


def _pdf_text(content: bytes) -> str:
    """The text drawn on the PDF's pages, one string per line. ReportLab
    writes each page's content stream ASCII85-encoded over Flate
    compression, and draws each string as (text) Tj."""
    drawn = []
    for stream in re.findall(rb"stream\r?\n(.*?)\r?\n?endstream", content, re.DOTALL):
        try:
            drawn.append(zlib.decompress(base64.a85decode(stream, adobe=True)).decode("latin-1"))
        except (ValueError, zlib.error):
            continue
    return "\n".join(re.findall(r"\((.*?)\) Tj", "\n".join(drawn)))


def test_balance_sheet_pdf_groups_fixed_assets_with_accumulated_depreciation() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="finpdf-admin5@example.com")
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    created = client.post(
        "/api/v1/fixed-assets",
        headers=headers,
        json={
            "name": "Generator",
            "asset_tag": "FA-PDF",
            "acquisition_date": "2024-01-01",
            "cost_minor": 120_000_00,
            "useful_life_months": 12,
            "opening_balance": True,
            "opening_accumulated_depreciation_minor": 30_000_00,
        },
    )
    assert created.status_code == 201, created.text

    response = client.get("/api/v1/financial-statements/balance-sheet/pdf", headers=headers)
    assert response.status_code == 200
    text = _pdf_text(response.content)
    rows = text.splitlines()
    # Fixed assets as one summary: at cost, less what's been written off,
    # net — the breakdown is the fixed asset register's, not the sheet's.
    cost = rows.index("Fixed assets at cost")
    assert rows[cost + 2] == "Less: Accumulated depreciation and amortisation"
    assert rows[cost + 4] == "Net fixed assets"
    # Accounts by name: the account numbers belong to the chart, not the
    # statement.
    assert "Opening Balance Equity" in rows
    assert not any(re.match(r"\d{4} ", row) for row in rows)
    # Sections with nothing in them are left out: no cash has moved, and
    # there are no liabilities or profit yet.
    assert "Current assets" not in rows
    assert "Profit and Loss Reserve" not in rows
    assert not any(row.startswith("Less: Current liabilities") for row in rows)
    # The vertical form: fixed assets first, then net current assets, net
    # assets, and capital and reserves, which equal them.
    order = ["Fixed assets", "Net current assets", "Net assets", "Capital and reserves"]
    assert [rows.index(label) for label in order] == sorted(rows.index(label) for label in order)


def test_email_balance_sheet_requires_a_recipient() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="finpdf-admin2@example.com")
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)

    missing = client.post(
        "/api/v1/financial-statements/balance-sheet/email", headers=headers, json={}
    )
    assert missing.status_code == 422

    sent = client.post(
        "/api/v1/financial-statements/balance-sheet/email",
        headers=headers,
        json={"to": "finance@example.com"},
    )
    # RESEND_API_KEY is unset in tests, so delivery itself fails — this
    # proves the request otherwise succeeded (recipient accepted, PDF built).
    assert sent.status_code == 502


def test_download_income_statement_pdf() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="finpdf-admin3@example.com")
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)

    response = client.get("/api/v1/financial-statements/income-statement/pdf", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")


def test_email_income_statement_requires_a_recipient() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="finpdf-admin4@example.com")
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)

    missing = client.post(
        "/api/v1/financial-statements/income-statement/email", headers=headers, json={}
    )
    assert missing.status_code == 422

    sent = client.post(
        "/api/v1/financial-statements/income-statement/email",
        headers=headers,
        json={"to": "finance@example.com"},
    )
    assert sent.status_code == 502


def test_manager_cannot_view_or_download_financial_statement_pdfs() -> None:
    org_id = create_org()
    create_account_with_membership(org_id, Role.MANAGER, email="finpdf-manager@example.com")
    manager_headers = auth_headers(login("finpdf-manager@example.com")["access_token"])

    balance_sheet_response = client.get(
        "/api/v1/financial-statements/balance-sheet/pdf", headers=manager_headers
    )
    assert balance_sheet_response.status_code == 403
    income_statement_response = client.get(
        "/api/v1/financial-statements/income-statement/pdf", headers=manager_headers
    )
    assert income_statement_response.status_code == 403


def _contractor_spend(headers: dict[str, str], amount: int, department_id: uuid.UUID) -> None:
    """Contractor spend allocated to a department, paid in cash, dated today."""
    claims = decode_token(headers["Authorization"].removeprefix("Bearer "), expected_type="access")
    with tenant_session(claims.org_id, claims.account_id, claims.role) as db:
        post_journal(
            db,
            org_id=claims.org_id,
            entry_date=today_lagos(),
            source_type=JournalSourceType.MANUAL_JOURNAL,
            source_id=uuid.uuid4(),
            source_event="test.manual_journal",
            description="Contractor",
            lines=[
                PostingLine(
                    account="contractor_expense", debit_minor=amount, department_id=department_id
                ),
                PostingLine(account="cash", credit_minor=amount),
            ],
            actor_account_id=claims.account_id,
        )


def test_income_statement_pdf_and_email_for_one_department(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="finpdf-department@example.com")
    client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    operations = create_department(org_id, name="Operations & Logistics")
    sales = create_department(org_id, name="Sales")
    _contractor_spend(headers, 40_000_00, operations)
    _contractor_spend(headers, 25_000_00, sales)
    params = {"department_id": str(operations)}

    response = client.get(
        "/api/v1/financial-statements/income-statement/pdf", headers=headers, params=params
    )
    assert response.status_code == 200, response.text
    rows = _pdf_text(response.content).splitlines()
    assert "Department: Operations &amp; Logistics" not in rows
    assert "Department: Operations & Logistics" in rows
    # Only the department's spend: none of the other department's, nor the
    # organisation's total.
    assert "40000.00 NGN" in rows
    assert "25000.00 NGN" not in rows
    assert "65000.00 NGN" not in rows

    whole = _pdf_text(
        client.get("/api/v1/financial-statements/income-statement/pdf", headers=headers).content
    ).splitlines()
    assert not any(row.startswith("Department:") for row in whole)
    assert "65000.00 NGN" in whole

    sent: list[dict[str, Any]] = []

    def _fake_send(**kwargs: Any) -> str:
        sent.append(kwargs)
        return "email-id"

    monkeypatch.setattr("app.services.document_email.send_email_with_attachment", _fake_send)
    emailed = client.post(
        "/api/v1/financial-statements/income-statement/email",
        headers=headers,
        params=params,
        json={"to": "finance@example.com"},
    )
    assert emailed.status_code == 204, emailed.text
    assert sent[0]["subject"].endswith("— Operations & Logistics")
    assert "Operations &amp; Logistics department" in sent[0]["html_body"]
    emailed_rows = _pdf_text(sent[0]["attachment_bytes"]).splitlines()
    assert "Department: Operations & Logistics" in emailed_rows
    assert "40000.00 NGN" in emailed_rows
    assert "65000.00 NGN" not in emailed_rows
