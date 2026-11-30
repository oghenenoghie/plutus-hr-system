from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)


def _admin_headers(org_id, email: str) -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def _seed_chart(headers: dict[str, str]) -> dict[str, dict]:
    response = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert response.status_code == 200, response.text
    accounts = client.get("/api/v1/chart-of-accounts", headers=headers)
    assert accounts.status_code == 200, accounts.text
    return {account["code"]: account for account in accounts.json()}


def test_income_and_expenditure_categories_map_to_matching_posting_accounts() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "accounting-categories-admin@example.com")
    accounts = _seed_chart(headers)

    expenditure = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "expenditure",
            "code": "OFFICE_SUPPLIES",
            "name": "Office supplies",
            "description": "Consumables and stationery",
            "chart_account_id": accounts["employee_expense"]["id"],
        },
    )
    assert expenditure.status_code == 201, expenditure.text
    assert expenditure.json()["chart_account_code"] == "employee_expense"
    assert expenditure.json()["category_type"] == "expenditure"

    income = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "income",
            "code": "SERVICE_FEES",
            "name": "Service fees",
            "chart_account_id": accounts["revenue"]["id"],
        },
    )
    assert income.status_code == 201, income.text
    assert income.json()["chart_account_code"] == "revenue"

    listed = client.get(
        "/api/v1/accounting-categories",
        headers=headers,
        params={"category_type": "income"},
    )
    assert listed.status_code == 200, listed.text
    assert [item["code"] for item in listed.json()] == ["SERVICE_FEES"]


def test_category_rejects_wrong_account_type_and_duplicate_code() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "accounting-categories-validation@example.com")
    accounts = _seed_chart(headers)
    wrong_type = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "income",
            "code": "WRONG_ACCOUNT",
            "name": "Wrong account",
            "chart_account_id": accounts["cash"]["id"],
        },
    )
    assert wrong_type.status_code == 400
    assert "revenue" in wrong_type.json()["detail"]

    payload = {
        "category_type": "expenditure",
        "code": "ADMIN_COSTS",
        "name": "Administrative costs",
        "chart_account_id": accounts["employee_expense"]["id"],
    }
    first = client.post("/api/v1/accounting-categories", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    duplicate = client.post("/api/v1/accounting-categories", headers=headers, json=payload)
    assert duplicate.status_code == 409


def test_category_update_can_change_mapping_and_deactivate() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "accounting-categories-update@example.com")
    accounts = _seed_chart(headers)
    created = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": "expenditure",
            "code": "TRAVEL",
            "name": "Travel",
            "chart_account_id": accounts["employee_expense"]["id"],
        },
    )
    assert created.status_code == 201, created.text
    updated = client.patch(
        f"/api/v1/accounting-categories/{created.json()['id']}",
        headers=headers,
        json={"name": "Travel and accommodation", "is_active": False},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Travel and accommodation"
    assert updated.json()["is_active"] is False
