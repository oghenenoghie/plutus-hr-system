from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _admin_headers(email: str) -> dict[str, str]:
    org_id = create_org()
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def test_chart_account_create_and_activation_are_audited() -> None:
    headers = _admin_headers("accounting-audit-chart@example.com")
    created = client.post(
        "/api/v1/chart-of-accounts",
        headers=headers,
        json={"code": "audit_receivable", "name": "Audit Receivable", "type": "asset"},
    )
    assert created.status_code == 201, created.text
    account_id = created.json()["id"]

    created_log = client.get(
        "/api/v1/audit-log",
        headers=headers,
        params={"entity_type": "chart_account", "entity_id": account_id},
    )
    assert created_log.status_code == 200, created_log.text
    assert created_log.json()[0]["action"] == "chart_account.create"
    assert created_log.json()[0]["event_metadata"]["code"] == "audit_receivable"

    deactivated = client.patch(
        f"/api/v1/chart-of-accounts/{account_id}",
        headers=headers,
        json={"is_active": False},
    )
    assert deactivated.status_code == 200, deactivated.text
    reactivated = client.patch(
        f"/api/v1/chart-of-accounts/{account_id}",
        headers=headers,
        json={"is_active": True},
    )
    assert reactivated.status_code == 200, reactivated.text

    status_log = client.get(
        "/api/v1/audit-log",
        headers=headers,
        params={"entity_type": "chart_account", "entity_id": account_id},
    )
    assert status_log.status_code == 200, status_log.text
    assert {entry["action"] for entry in status_log.json()} >= {
        "chart_account.create",
        "chart_account.deactivate",
        "chart_account.activate",
    }


def test_company_bank_account_creation_is_audited_without_full_account_number() -> None:
    headers = _admin_headers("accounting-audit-bank@example.com")
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text

    created = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0123456789",
            "account_name": "Audit Test Operating Account",
            "chart_account_code": "cash",
        },
    )
    assert created.status_code == 201, created.text
    bank_account_id = created.json()["id"]

    log = client.get(
        "/api/v1/audit-log",
        headers=headers,
        params={"entity_type": "company_bank_account", "entity_id": bank_account_id},
    )
    assert log.status_code == 200, log.text
    assert len(log.json()) == 1
    event = log.json()[0]
    assert event["action"] == "company_bank_account.create"
    assert event["event_metadata"]["account_number_last4"] == "6789"
    assert "0123456789" not in str(event["event_metadata"])
