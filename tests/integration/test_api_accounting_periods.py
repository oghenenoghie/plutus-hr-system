import uuid
from datetime import date

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.db import tenant_session
from app.models import JournalEntry, JournalSourceType, LedgerEntry, Role
from app.services.accounting_periods import PeriodLockedError, require_open_period
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _period_admin() -> tuple[uuid.UUID, dict[str, str], uuid.UUID]:
    org_id = create_org()
    email = "accounting-period-admin-" + uuid.uuid4().hex + "@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return org_id, auth_headers(tokens["access_token"]), account_id


def test_generate_close_reopen_and_enforce_accounting_period() -> None:
    org_id, headers, account_id = _period_admin()
    generated = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": 2026, "start_month": 1},
    )
    assert generated.status_code == 201, generated.text
    periods = generated.json()
    assert len(periods) == 12
    assert periods[0]["name"] == "2026-01"
    assert periods[0]["start_date"] == "2026-01-01"
    assert periods[-1]["end_date"] == "2026-12-31"

    period_id = periods[0]["id"]
    closed = client.post(f"/api/v1/accounting-periods/{period_id}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "closed"

    with (
        tenant_session(org_id, account_id, Role.ADMIN) as db,
        pytest.raises(PeriodLockedError, match="closed accounting period"),
    ):
        require_open_period(db, org_id=org_id, entry_date=date(2026, 1, 15))

    with tenant_session(org_id, account_id, Role.ADMIN) as db:
        journal = JournalEntry(
            org_id=org_id,
            entry_date=date(2026, 1, 15),
            source_type=JournalSourceType.MANUAL_JOURNAL,
            source_id=uuid.uuid4(),
            source_event="test.closed_period",
            description="Attempted posting into closed period",
            created_by=account_id,
        )
        db.add(journal)
        db.flush()
        db.add(
            LedgerEntry(
                org_id=org_id,
                journal_entry_id=journal.id,
                account="cash",
                debit_minor=100,
                credit_minor=0,
                description="Should be blocked by database trigger",
            )
        )
        with pytest.raises(IntegrityError, match="closed accounting period"):
            db.flush()
        # Roll back the failed flush before the tenant session exits.
        db.rollback()

    reopened = client.post(
        f"/api/v1/accounting-periods/{period_id}/reopen",
        headers=headers,
        json={"reason": "Correct a prior-period posting"},
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["status"] == "open"
    assert reopened.json()["reopen_reason"] == "Correct a prior-period posting"

    with tenant_session(org_id, account_id, Role.ADMIN) as db:
        require_open_period(db, org_id=org_id, entry_date=date(2026, 1, 15))


def test_period_generation_rejects_duplicate_year_and_overlapping_ranges() -> None:
    _org_id, headers, _account_id = _period_admin()
    first = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": 2026, "start_month": 4},
    )
    assert first.status_code == 201, first.text

    duplicate = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": 2026, "start_month": 1},
    )
    assert duplicate.status_code == 409

    overlap = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": 2027, "start_month": 1},
    )
    assert overlap.status_code == 409
    assert "overlap" in overlap.json()["detail"]
