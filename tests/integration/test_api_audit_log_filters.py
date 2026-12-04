import uuid
from datetime import UTC, datetime, timedelta

from app.core.db import tenant_session
from app.models import Role
from app.models.audit_log import AuditLog
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _auditor(org_id: uuid.UUID, email: str) -> tuple[uuid.UUID, dict[str, str]]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return account_id, auth_headers(tokens["access_token"])


def _record(org_id: uuid.UUID, *, at: datetime, action: str, account_id: uuid.UUID | None) -> None:
    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        db.add(
            AuditLog(
                org_id=org_id,
                account_id=account_id,
                role="admin",
                action=action,
                entity_type="test_entity",
                entity_id=uuid.uuid4(),
                event_metadata={},
                created_at=at,
            )
        )


def _actions(headers: dict[str, str], **params: object) -> list[str]:
    response = client.get(
        "/api/v1/audit-log", headers=headers, params={"entity_type": "test_entity", **params}
    )
    assert response.status_code == 200, response.text
    return [entry["action"] for entry in response.json()]


def test_dates_are_nigeria_calendar_days() -> None:
    org_id = create_org()
    _account, headers = _auditor(org_id, "audit-filter-1@example.com")
    # 22:30 UTC is 23:30 in Lagos on 1 March; 23:30 UTC is already 2 March there.
    _record(
        org_id, at=datetime(2026, 3, 1, 22, 30, tzinfo=UTC), action="late.first", account_id=None
    )
    _record(
        org_id, at=datetime(2026, 3, 1, 23, 30, tzinfo=UTC), action="early.second", account_id=None
    )

    assert _actions(headers, from_date="2026-03-02") == ["early.second"]
    assert _actions(headers, to_date="2026-03-01") == ["late.first"]
    assert _actions(headers, from_date="2026-03-01", to_date="2026-03-02") == [
        "early.second",
        "late.first",
    ]


def test_events_can_be_filtered_by_the_login_that_recorded_them() -> None:
    org_id = create_org()
    first, headers = _auditor(org_id, "audit-filter-2a@example.com")
    second = create_account_with_membership(
        org_id, Role.ACCOUNTANT, email="audit-filter-2b@example.com"
    )
    now = datetime.now(UTC)
    _record(org_id, at=now - timedelta(minutes=2), action="by.first", account_id=first)
    _record(org_id, at=now - timedelta(minutes=1), action="by.second", account_id=second)

    assert _actions(headers, account_id=str(second)) == ["by.second"]
    assert _actions(headers, account_id=str(first)) == ["by.first"]
    # The existing filters still work alongside the new ones.
    assert _actions(headers, account_id=str(first), action="by.second") == []


def test_pages_cover_every_event_once_in_newest_first_order() -> None:
    org_id = create_org()
    _account, headers = _auditor(org_id, "audit-filter-3@example.com")
    moment = datetime(2026, 4, 10, 9, 0, tzinfo=UTC)
    # Two share a timestamp: paging must still neither repeat nor skip one.
    for index, offset_minutes in enumerate([0, 1, 1, 2, 3]):
        _record(
            org_id,
            at=moment + timedelta(minutes=offset_minutes),
            action=f"event.{index}",
            account_id=None,
        )

    pages = [_actions(headers, limit=2, offset=offset) for offset in (0, 2, 4)]
    assert [len(page) for page in pages] == [2, 2, 1]
    seen = [action for page in pages for action in page]
    assert sorted(seen) == [f"event.{index}" for index in range(5)]
    assert seen[0] == "event.4"
    assert seen[-1] == "event.0"
    assert _actions(headers, limit=2, offset=6) == []


def test_a_range_that_ends_before_it_starts_is_refused() -> None:
    org_id = create_org()
    _account, headers = _auditor(org_id, "audit-filter-4@example.com")
    response = client.get(
        "/api/v1/audit-log",
        headers=headers,
        params={"from_date": "2026-05-02", "to_date": "2026-05-01"},
    )
    assert response.status_code == 400
    negative = client.get("/api/v1/audit-log", headers=headers, params={"offset": -1})
    assert negative.status_code == 422
