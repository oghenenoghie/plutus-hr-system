from datetime import timedelta

from app.models import Role
from app.models.journal_entry import JournalSourceType
from app.services.general_ledger import DOCUMENT_REVERSAL_FLOWS
from app.services.posting import today_lagos
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
    login_with_mfa,
    post_manual_journal_for_test,
)

_CAPITAL_LINES = [
    {"account_code": "cash", "debit_minor": 250_000_00},
    {"account_code": "net_pay_payable", "credit_minor": 250_000_00},
]


def _admin_headers(org_id, email: str) -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def _seeded_org(email: str) -> tuple[object, dict[str, str]]:
    org_id = create_org()
    headers = _admin_headers(org_id, email)
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return org_id, headers


def _reverse(headers: dict[str, str], journal_id: object, **body: object):
    return client.post(
        f"/api/v1/general-ledger/journal-entries/{journal_id}/reverse",
        headers=headers,
        json={"reason": "Posted to the wrong account", **body},
    )


def test_a_manual_journal_is_reversed_with_mirrored_lines_and_links_both_ways() -> None:
    _org_id, headers = _seeded_org("reverse-1@example.com")
    journal_id = post_manual_journal_for_test(
        headers, description="Owner capital", lines=_CAPITAL_LINES
    )

    reversed_ = _reverse(headers, journal_id)
    assert reversed_.status_code == 200, reversed_.text
    reversal = reversed_.json()
    assert reversal["reversal_of_id"] == str(journal_id)
    assert reversal["source_type"] == "reversal"
    assert reversal["reversal_reason"] == "Posted to the wrong account"
    assert reversal["entry_date"] == today_lagos().isoformat()
    mirrored = {
        (line["account"], line["debit_minor"], line["credit_minor"]) for line in reversal["lines"]
    }
    assert mirrored == {("cash", 0, 250_000_00), ("net_pay_payable", 250_000_00, 0)}

    original = client.get(f"/api/v1/general-ledger/journals/{journal_id}", headers=headers)
    assert original.status_code == 200, original.text
    assert original.json()["reversed_by_id"] == reversal["id"]
    assert original.json()["reversal_of_id"] is None

    ledger = client.get("/api/v1/general-ledger/accounts/cash/ledger", headers=headers)
    assert ledger.status_code == 200, ledger.text
    entries = ledger.json()["entries"]
    assert [(e["reversed_by_id"], e["reversal_of_id"]) for e in entries] == [
        (reversal["id"], None),
        (None, str(journal_id)),
    ]
    assert ledger.json()["closing_balance_minor"] == 0

    audit = client.get(
        "/api/v1/audit-log", headers=headers, params={"action": "journal.reverse"}
    ).json()
    assert len(audit) == 1
    assert audit[0]["entity_id"] == str(journal_id)
    assert audit[0]["event_metadata"]["reversal_journal_id"] == reversal["id"]


def test_a_journal_cannot_be_reversed_twice_and_a_reversal_cannot_be_reversed() -> None:
    _org_id, headers = _seeded_org("reverse-2@example.com")
    journal_id = post_manual_journal_for_test(
        headers, description="Owner capital", lines=_CAPITAL_LINES
    )
    first = _reverse(headers, journal_id)
    assert first.status_code == 200, first.text

    again = _reverse(headers, journal_id)
    assert again.status_code == 409
    assert "already been reversed" in again.json()["detail"]

    of_reversal = _reverse(headers, first.json()["id"])
    assert of_reversal.status_code == 409
    assert "cannot itself be reversed" in of_reversal.json()["detail"]


def test_a_journal_posted_by_a_bill_is_refused_with_where_to_correct_it() -> None:
    _org_id, headers = _seeded_org("reverse-3@example.com")
    vendor_id = client.post(
        "/api/v1/vendors", headers=headers, json={"name": "Reversal Vendor"}
    ).json()["id"]
    bill = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": "REV-BILL-1",
            "bill_date": today_lagos().isoformat(),
            "due_date": today_lagos().isoformat(),
            "expense_account_code": "contractor_expense",
            "amount_minor": 50_000_00,
        },
    )
    assert bill.status_code == 201, bill.text
    approved = client.post(f"/api/v1/bills/{bill.json()['id']}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    ledger = client.get("/api/v1/general-ledger/accounts/accounts_payable/ledger", headers=headers)
    bill_journal_id = ledger.json()["entries"][0]["journal_entry_id"]

    refused = _reverse(headers, bill_journal_id)
    assert refused.status_code == 409
    assert "Void the bill" in refused.json()["detail"]
    # Nothing was posted.
    after = client.get("/api/v1/general-ledger/accounts/accounts_payable/ledger", headers=headers)
    assert len(after.json()["entries"]) == 1


def test_reversal_needs_a_reason_an_open_period_and_a_date_not_before_the_journal() -> None:
    _org_id, headers = _seeded_org("reverse-4@example.com")
    journal_id = post_manual_journal_for_test(
        headers, description="Owner capital", lines=_CAPITAL_LINES
    )

    blank = _reverse(headers, journal_id, reason="   ")
    assert blank.status_code == 400
    missing = client.post(
        f"/api/v1/general-ledger/journal-entries/{journal_id}/reverse", headers=headers, json={}
    )
    assert missing.status_code == 422

    too_early = _reverse(
        headers, journal_id, reversal_date=(today_lagos() - timedelta(days=1)).isoformat()
    )
    assert too_early.status_code == 400
    assert "before the journal's date" in too_early.json()["detail"]

    locked = client.patch(
        "/api/v1/accounting-settings",
        headers=headers,
        json={"lock_date": today_lagos().isoformat()},
    )
    assert locked.status_code == 200, locked.text
    in_locked_period = _reverse(headers, journal_id)
    assert in_locked_period.status_code == 400

    # A later date, after the lock, is accepted.
    later = _reverse(
        headers, journal_id, reversal_date=(today_lagos() + timedelta(days=1)).isoformat()
    )
    assert later.status_code == 200, later.text


def test_unknown_journal_is_404_and_non_accounting_roles_are_denied() -> None:
    org_id, headers = _seeded_org("reverse-5@example.com")
    missing = _reverse(headers, "00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404

    journal_id = post_manual_journal_for_test(
        headers, description="Owner capital", lines=_CAPITAL_LINES
    )
    create_account_with_membership(org_id, Role.MANAGER, email="reverse-manager@example.com")
    manager = auth_headers(login("reverse-manager@example.com")["access_token"])
    denied = _reverse(manager, journal_id)
    assert denied.status_code == 403


def test_every_document_journal_type_says_where_to_correct_it() -> None:
    non_manual = {t for t in JournalSourceType if t is not JournalSourceType.MANUAL_JOURNAL}
    assert non_manual == set(DOCUMENT_REVERSAL_FLOWS)
