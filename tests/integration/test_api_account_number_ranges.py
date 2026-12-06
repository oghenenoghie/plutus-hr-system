"""Account-number ranges in the accounting settings (audit A3, §16.3) and
the proposed default chart, shown as a preview pending an accountant's
review (§15.3, A27)."""

import uuid

from sqlalchemy import select

from app.core.db import tenant_session
from app.models import Role
from app.models.accounting_settings import AccountingSettings
from app.models.audit_log import AuditLog
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
    post_manual_journal_for_test,
)

RANGES = "/api/v1/accounting-settings/account-number-ranges"
ACCOUNTS = "/api/v1/chart-of-accounts"


def _headers(org_id: uuid.UUID, role: Role) -> dict[str, str]:
    email = f"numbering-{role.value}-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, role, email=email)
    return auth_headers(login(email)["access_token"])


def _by_category(response_json: list[dict]) -> dict[str, dict]:
    return {entry["category"]: entry for entry in response_json}


def test_ranges_default_to_the_built_in_ones() -> None:
    org_id = create_org()
    response = client.get(RANGES, headers=_headers(org_id, Role.ADMIN))
    assert response.status_code == 200, response.text
    ranges = _by_category(response.json())
    assert len(ranges) == 9
    assert ranges["current_asset"] == {
        "category": "current_asset",
        "category_label": "Current assets",
        "type": "asset",
        "range_from": 1000,
        "range_to": 1499,
        "default_from": 1000,
        "default_to": 1499,
        "is_default": True,
        "accounts_outside": 0,
    }
    assert ranges["operating_expense"]["range_to"] == 7999


def test_moving_a_range_checks_new_and_changed_numbers_only() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.ADMIN)
    client.post(f"{ACCOUNTS}/seed-defaults", headers=headers)
    old = client.post(
        ACCOUNTS,
        headers=headers,
        json={"name": "Training Income", "type": "revenue", "account_number": "4700"},
    )
    assert old.status_code == 201, old.text
    old_id = old.json()["id"]

    moved = client.put(
        RANGES,
        headers=headers,
        json={
            "ranges": [
                {"category": "revenue", "range_from": 4000, "range_to": 4499},
                {"category": "other_income", "range_from": 4500, "range_to": 4999},
            ]
        },
    )
    assert moved.status_code == 200, moved.text
    ranges = _by_category(moved.json())
    assert (ranges["revenue"]["range_from"], ranges["revenue"]["range_to"]) == (4000, 4499)
    assert ranges["revenue"]["is_default"] is False
    # 4700 is now outside the revenue range; the change is allowed and the
    # account is reported, not renumbered.
    assert ranges["revenue"]["accounts_outside"] == 1
    assert ranges["current_asset"]["is_default"] is True
    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        stored = db.scalar(
            select(AccountingSettings.account_number_ranges).where(
                AccountingSettings.org_id == org_id
            )
        )
        assert stored == {"revenue": [4000, 4499], "other_income": [4500, 4999]}
        event = db.scalar(
            select(AuditLog).where(
                AuditLog.org_id == org_id,
                AuditLog.action == "accounting_settings.account_number_ranges.update",
            )
        )
        assert event is not None
        assert event.event_metadata["changes"]["revenue"] == {
            "from": [4000, 4799],
            "to": [4000, 4499],
        }

    # The account outside the new range keeps its number and keeps working:
    # it can be renamed (even with its unchanged number sent back),
    # deactivated and reactivated, and posted to.
    renamed = client.patch(
        f"{ACCOUNTS}/{old_id}",
        headers=headers,
        json={"name": "Training Fees", "account_number": "4700", "category": "revenue"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["account_number"] == "4700"
    for active in (False, True):
        toggled = client.patch(f"{ACCOUNTS}/{old_id}", headers=headers, json={"is_active": active})
        assert toggled.status_code == 200, toggled.text
    post_manual_journal_for_test(
        headers,
        description="Training fees received",
        lines=[
            {"account_code": "cash", "debit_minor": 50_000},
            {"account_code": "acct_4700", "credit_minor": 50_000},
        ],
    )

    # A changed number is checked against the new range...
    renumbered_out = client.patch(
        f"{ACCOUNTS}/{old_id}", headers=headers, json={"account_number": "4750"}
    )
    assert renumbered_out.status_code == 400
    assert "4000–4499" in renumbered_out.json()["detail"]
    # ...and a number inside it is accepted. The code ledger lines post to
    # never changes.
    renumbered = client.patch(
        f"{ACCOUNTS}/{old_id}", headers=headers, json={"account_number": "4400"}
    )
    assert renumbered.status_code == 200, renumbered.text
    assert renumbered.json()["account_number"] == "4400"
    assert renumbered.json()["code"] == "acct_4700"
    # Moving to a category whose range the number isn't in is refused.
    wrong_category = client.patch(
        f"{ACCOUNTS}/{old_id}", headers=headers, json={"category": "other_income"}
    )
    assert wrong_category.status_code == 400
    assert "4500–4999" in wrong_category.json()["detail"]
    taken = client.patch(f"{ACCOUNTS}/{old_id}", headers=headers, json={"account_number": "4000"})
    assert taken.status_code == 400
    assert "already in use" in taken.json()["detail"]

    # New accounts are numbered and checked in the new ranges.
    out_of_range = client.post(
        ACCOUNTS,
        headers=headers,
        json={"name": "Licences", "type": "revenue", "account_number": "4600"},
    )
    assert out_of_range.status_code == 400
    assert "4000–4499" in out_of_range.json()["detail"]
    next_other = client.get(
        f"{ACCOUNTS}/next-number", headers=headers, params={"category": "other_income"}
    )
    assert next_other.json() == {
        "category": "other_income",
        "account_number": "4500",
        "range_from": 4500,
        "range_to": 4999,
    }

    after = _by_category(client.get(RANGES, headers=headers).json())
    assert after["revenue"]["accounts_outside"] == 0

    # Sending the defaults back clears the organisation's own ranges.
    reset = client.put(
        RANGES,
        headers=headers,
        json={
            "ranges": [
                {"category": "revenue", "range_from": 4000, "range_to": 4799},
                {"category": "other_income", "range_from": 4800, "range_to": 4999},
            ]
        },
    )
    assert reset.status_code == 200, reset.text
    assert all(entry["is_default"] for entry in reset.json())
    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        assert (
            db.scalar(
                select(AccountingSettings.account_number_ranges).where(
                    AccountingSettings.org_id == org_id
                )
            )
            is None
        )


def test_invalid_ranges_are_rejected_and_nothing_is_stored() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.ADMIN)

    overlap = client.put(
        RANGES,
        headers=headers,
        json={"ranges": [{"category": "revenue", "range_from": 4000, "range_to": 4899}]},
    )
    assert overlap.status_code == 400
    assert "overlap" in overlap.json()["detail"]

    too_short = client.put(
        RANGES,
        headers=headers,
        json={"ranges": [{"category": "equity", "range_from": 300, "range_to": 399}]},
    )
    assert too_short.status_code == 400
    assert "four digits" in too_short.json()["detail"]

    repeated = client.put(
        RANGES,
        headers=headers,
        json={
            "ranges": [
                {"category": "equity", "range_from": 3000, "range_to": 3499},
                {"category": "equity", "range_from": 3500, "range_to": 3999},
            ]
        },
    )
    assert repeated.status_code == 422

    assert all(entry["is_default"] for entry in client.get(RANGES, headers=headers).json())


def test_next_number_with_a_parent_lands_next_to_it() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.ADMIN)
    group = client.post(
        ACCOUNTS,
        headers=headers,
        json={
            "name": "Accrued Liabilities",
            "type": "liability",
            "category": "current_liability",
            "account_number": "2300",
            "is_posting": False,
        },
    )
    assert group.status_code == 201, group.text

    plain = client.get(
        f"{ACCOUNTS}/next-number", headers=headers, params={"category": "current_liability"}
    )
    assert plain.json()["account_number"] == "2000"
    under_parent = client.get(
        f"{ACCOUNTS}/next-number",
        headers=headers,
        params={"category": "current_liability", "parent_id": group.json()["id"]},
    )
    assert under_parent.status_code == 200, under_parent.text
    assert under_parent.json()["account_number"] == "2310"

    child = client.post(
        ACCOUNTS,
        headers=headers,
        json={
            "name": "Accrued Audit Fees",
            "type": "liability",
            "category": "current_liability",
            "parent_id": group.json()["id"],
        },
    )
    assert child.status_code == 201, child.text
    assert child.json()["account_number"] == "2310"


def test_template_is_a_preview_pending_review_and_changes_nothing() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.ADMIN)
    client.post(f"{ACCOUNTS}/seed-defaults", headers=headers)
    before = client.get(ACCOUNTS, headers=headers).json()

    response = client.get(f"{ACCOUNTS}/template", headers=headers)
    assert response.status_code == 200, response.text
    template = response.json()
    assert template["review_status"] == "pending_accountant_review"
    assert "never applied" in template["review_note"]
    lines = {line["code"]: line for line in template["accounts"]}
    assert lines["cash"]["in_chart"] is True
    assert lines["cash"]["account_number"] == "1000"
    assert lines["rent_expense"]["in_chart"] is False
    assert lines["rent_expense"]["kind"] == "optional"
    assert lines["hdr_payroll_liabilities"]["is_posting"] is False
    assert all(line["in_range"] for line in template["accounts"])

    # Nothing was added to or changed in the chart.
    assert client.get(ACCOUNTS, headers=headers).json() == before


def test_who_can_read_and_change_ranges_and_the_template() -> None:
    org_id = create_org()
    body = {"ranges": [{"category": "equity", "range_from": 3000, "range_to": 3499}]}

    for role in (Role.ACCOUNTANT, Role.ADMIN):
        headers = _headers(org_id, role)
        assert client.get(RANGES, headers=headers).status_code == 200
        assert client.put(RANGES, headers=headers, json=body).status_code == 200
        assert client.get(f"{ACCOUNTS}/template", headers=headers).status_code == 200

    # A payroll manager and an auditor can read the accounting settings, so
    # they can read the ranges and preview the template, but not change them.
    for role in (Role.PAYROLL_MANAGER, Role.AUDITOR):
        headers = _headers(org_id, role)
        assert client.get(RANGES, headers=headers).status_code == 200
        assert client.put(RANGES, headers=headers, json=body).status_code == 403
        assert client.get(f"{ACCOUNTS}/template", headers=headers).status_code == 200

    for role in (Role.HR_MANAGER, Role.EMPLOYEE):
        headers = _headers(org_id, role)
        assert client.get(RANGES, headers=headers).status_code == 403
        assert client.put(RANGES, headers=headers, json=body).status_code == 403
        assert client.get(f"{ACCOUNTS}/template", headers=headers).status_code == 403
