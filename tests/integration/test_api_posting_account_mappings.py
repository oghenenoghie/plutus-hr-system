import uuid

from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
)


def _headers(org_id: uuid.UUID, role: Role, email: str) -> dict[str, str]:
    create_account_with_membership(org_id, role, email=email)
    return auth_headers(login(email)["access_token"])


def test_admin_can_map_cash_role_to_active_asset_account() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.ADMIN, f"mapping-admin-{uuid.uuid4()}@example.com")
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    cash = next(row for row in seeded.json() if row["code"] == "cash")
    defaults = client.get("/api/v1/posting-account-mappings", headers=headers)
    assert defaults.status_code == 200, defaults.text
    assert any(
        row["role"] == "CASH_DEFAULT" and row["account_code"] == "cash"
        for row in defaults.json()
    )

    updated = client.put(
        "/api/v1/posting-account-mappings/CASH_DEFAULT",
        headers=headers,
        json={"chart_account_id": cash["id"]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["role"] == "CASH_DEFAULT"
    assert updated.json()["account_code"] == "cash"
    assert updated.json()["account_type"] == "asset"

    listed = client.get("/api/v1/posting-account-mappings", headers=headers)
    assert listed.status_code == 200, listed.text
    assert any(row["role"] == "CASH_DEFAULT" for row in listed.json())


def test_posting_mapping_rejects_wrong_account_type_and_unknown_role() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.ADMIN, f"mapping-guard-{uuid.uuid4()}@example.com")
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    revenue = next(row for row in seeded.json() if row["code"] == "revenue")

    wrong_type = client.put(
        "/api/v1/posting-account-mappings/CASH_DEFAULT",
        headers=headers,
        json={"chart_account_id": revenue["id"]},
    )
    assert wrong_type.status_code == 400
    assert "requires an account type" in wrong_type.json()["detail"]

    unknown = client.put(
        "/api/v1/posting-account-mappings/NOT_A_ROLE",
        headers=headers,
        json={"chart_account_id": revenue["id"]},
    )
    assert unknown.status_code == 400
    assert "unknown posting role" in unknown.json()["detail"]


def test_employee_cannot_view_or_change_posting_mappings() -> None:
    org_id = create_org()
    headers = _headers(org_id, Role.EMPLOYEE, f"mapping-employee-{uuid.uuid4()}@example.com")
    denied = client.get("/api/v1/posting-account-mappings", headers=headers)
    assert denied.status_code == 403
