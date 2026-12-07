"""Expense claims and policy limits linked to expenditure categories."""

import uuid

from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_employee,
    create_org,
    login,
    login_with_mfa,
)


def _manager_headers(org_id: uuid.UUID) -> dict[str, str]:
    # An accountant: they manage expenses like a payroll manager and can also
    # maintain the category catalogue (accounting.settings.manage).
    email = f"expense-categories-manager-{uuid.uuid4()}@example.com"
    account_id = create_account_with_membership(org_id, Role.ACCOUNTANT, email=email)
    return auth_headers(login_with_mfa(account_id, email, Role.ACCOUNTANT)["access_token"])


def _employee_headers(org_id: uuid.UUID) -> dict[str, str]:
    email = f"expense-categories-employee-{uuid.uuid4()}@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    create_employee(org_id, account_id=account_id, employee_number=f"EMP-{uuid.uuid4().hex[:6]}")
    return auth_headers(login(email)["access_token"])


def _expense_account(headers: dict[str, str], name: str) -> dict:
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    created = client.post(
        "/api/v1/chart-of-accounts", headers=headers, json={"name": name, "type": "expense"}
    )
    assert created.status_code == 201, created.text
    return created.json()


def _category(
    headers: dict[str, str],
    *,
    code: str,
    name: str,
    chart_account_id: str,
    category_type: str = "expenditure",
) -> dict:
    created = client.post(
        "/api/v1/accounting-categories",
        headers=headers,
        json={
            "category_type": category_type,
            "code": code,
            "name": name,
            "chart_account_id": chart_account_id,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def _claim(headers: dict[str, str], amount_minor: int = 5_000_00, **category: str) -> object:
    return client.post(
        "/api/v1/expenses/me",
        headers=headers,
        json={
            **category,
            "description": "Client visit",
            "amount_minor": amount_minor,
            "expense_date": "2026-01-15",
        },
    )


def _ledger_debits(headers: dict[str, str], account_code: str) -> int:
    rows = client.get(f"/api/v1/general-ledger/entries?account={account_code}", headers=headers)
    assert rows.status_code == 200, rows.text
    return sum(row["debit_minor"] for row in rows.json())


def test_claim_filed_under_a_category_posts_to_its_mapped_account() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)
    travel_account = _expense_account(manager, "Travel expense")
    travel = _category(
        manager,
        code="EXP-004",
        name="Travel",
        chart_account_id=travel_account["id"],
    )

    # Employees can't read the accounting catalogue, but can list the
    # categories a claim can be filed under.
    assert client.get("/api/v1/accounting-categories", headers=employee).status_code == 403
    options = client.get("/api/v1/expenses/categories", headers=employee)
    assert options.status_code == 200, options.text
    assert options.json() == [{"id": travel["id"], "code": "EXP-004", "name": "Travel"}]

    submitted = _claim(employee, accounting_category_id=travel["id"])
    assert submitted.status_code == 201, submitted.text
    assert submitted.json()["accounting_category_id"] == travel["id"]
    assert submitted.json()["category"] == "Travel"

    approved = client.post(f"/api/v1/expenses/{submitted.json()['id']}/approve", headers=manager)
    assert approved.status_code == 200, approved.text
    assert _ledger_debits(manager, travel_account["code"]) == 5_000_00
    assert _ledger_debits(manager, "employee_expense") == 0

    audit = client.get("/api/v1/audit-log?action=expense.submit", headers=manager)
    assert audit.status_code == 200, audit.text
    assert audit.json()[0]["event_metadata"]["accounting_category_id"] == travel["id"]


def test_claim_text_must_name_a_category_once_the_organisation_has_them() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)
    account = _expense_account(manager, "Meals expense")
    meals = _category(manager, code="EXP-006", name="Meals", chart_account_id=account["id"])

    # The old text field still works when it names a category, ignoring case.
    by_text = _claim(employee, category="  meals ")
    assert by_text.status_code == 201, by_text.text
    assert by_text.json()["accounting_category_id"] == meals["id"]
    assert by_text.json()["category"] == "Meals"

    unknown = _claim(employee, category="Fuel")
    assert unknown.status_code == 400
    assert "no active expense category is named 'Fuel'" in unknown.json()["detail"]

    missing = _claim(employee)
    assert missing.status_code == 422


def test_claim_category_must_be_an_active_expenditure_category_of_the_organisation() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)
    account = _expense_account(manager, "Office expense")
    office = _category(manager, code="EXP-007", name="Office", chart_account_id=account["id"])
    accounts = {
        row["code"]: row for row in client.get("/api/v1/chart-of-accounts", headers=manager).json()
    }
    income = _category(
        manager,
        code="INC-010",
        name="Fees",
        chart_account_id=accounts["revenue"]["id"],
        category_type="income",
    )

    other_org = create_org()
    other_manager = _manager_headers(other_org)
    other_account = _expense_account(other_manager, "Other expense")
    foreign = _category(
        other_manager, code="EXP-007", name="Office", chart_account_id=other_account["id"]
    )

    for category_id in (income["id"], foreign["id"], str(uuid.uuid4())):
        refused = _claim(employee, accounting_category_id=category_id)
        assert refused.status_code == 400, refused.text
        assert "active expense category" in refused.json()["detail"]

    deactivated = client.patch(
        f"/api/v1/accounting-categories/{office['id']}",
        headers=manager,
        json={"is_active": False},
    )
    assert deactivated.status_code == 200, deactivated.text
    assert client.get("/api/v1/expenses/categories", headers=employee).json() == []
    assert _claim(employee, accounting_category_id=office["id"]).status_code == 400

    # With no active expenditure category left, free text is accepted again,
    # unlinked, and charged to the default employee expense account.
    legacy = _claim(employee, category="Office")
    assert legacy.status_code == 201, legacy.text
    assert legacy.json()["accounting_category_id"] is None
    approved = client.post(f"/api/v1/expenses/{legacy.json()['id']}/approve", headers=manager)
    assert approved.status_code == 200, approved.text
    assert _ledger_debits(manager, "employee_expense") == 5_000_00


def test_approval_is_refused_when_the_category_account_can_no_longer_take_postings() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)
    account = _expense_account(manager, "Training expense")
    training = _category(manager, code="EXP-008", name="Training", chart_account_id=account["id"])
    submitted = _claim(employee, accounting_category_id=training["id"])
    assert submitted.status_code == 201, submitted.text

    deactivated = client.patch(
        f"/api/v1/chart-of-accounts/{account['id']}", headers=manager, json={"is_active": False}
    )
    assert deactivated.status_code == 200, deactivated.text

    approved = client.post(f"/api/v1/expenses/{submitted.json()['id']}/approve", headers=manager)
    assert approved.status_code == 400
    assert "not active and postable" in approved.json()["detail"]
    claims = client.get("/api/v1/expenses", headers=manager).json()
    assert [row["status"] for row in claims] == ["pending"]


def test_category_policy_limit_caps_claims_and_is_shared_with_the_text_route() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)
    account = _expense_account(manager, "Travel expense")
    travel = _category(manager, code="EXP-004", name="Travel", chart_account_id=account["id"])

    limit = client.put(
        f"/api/v1/expenses/policy-limits/categories/{travel['id']}",
        headers=manager,
        json={"max_amount_minor": 10_000_00},
    )
    assert limit.status_code == 200, limit.text
    assert limit.json()["accounting_category_id"] == travel["id"]
    assert limit.json()["category"] == "Travel"

    over_by_id = _claim(employee, 15_000_00, accounting_category_id=travel["id"])
    assert over_by_id.status_code == 400
    assert "capped at" in over_by_id.json()["detail"]
    assert _claim(employee, 15_000_00, category="EXP-004").status_code == 400
    assert _claim(employee, 9_000_00, accounting_category_id=travel["id"]).status_code == 201

    # The text route names the same category, so it updates the same limit.
    by_text = client.put(
        "/api/v1/expenses/policy-limits/travel",
        headers=manager,
        json={"max_amount_minor": 20_000_00},
    )
    assert by_text.status_code == 200, by_text.text
    assert by_text.json()["id"] == limit.json()["id"]
    listed = client.get("/api/v1/expenses/policy-limits", headers=manager).json()
    assert [(row["accounting_category_id"], row["max_amount_minor"]) for row in listed] == [
        (travel["id"], 20_000_00)
    ]
    assert _claim(employee, 15_000_00, accounting_category_id=travel["id"]).status_code == 201

    # Text that names no category can't set a limit once categories exist.
    unknown = client.put(
        "/api/v1/expenses/policy-limits/Fuel",
        headers=manager,
        json={"max_amount_minor": 1_000_00},
    )
    assert unknown.status_code == 400
    assert "no active expense category is named 'Fuel'" in unknown.json()["detail"]

    removed = client.delete(
        f"/api/v1/expenses/policy-limits/categories/{travel['id']}", headers=manager
    )
    assert removed.status_code == 204, removed.text
    assert client.get("/api/v1/expenses/policy-limits", headers=manager).json() == []
    assert _claim(employee, 50_000_00, accounting_category_id=travel["id"]).status_code == 201
    again = client.delete(
        f"/api/v1/expenses/policy-limits/categories/{travel['id']}", headers=manager
    )
    assert again.status_code == 404


def test_text_limit_update_is_refused_when_the_name_now_points_at_another_category() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    account = _expense_account(manager, "Travel expense")
    original = _category(manager, code="EXP-004", name="Travel", chart_account_id=account["id"])
    limit = client.put(
        "/api/v1/expenses/policy-limits/Travel",
        headers=manager,
        json={"max_amount_minor": 10_000_00},
    )
    assert limit.status_code == 200, limit.text
    assert limit.json()["accounting_category_id"] == original["id"]

    # The category is renamed and a new one takes its old name: the limit
    # still belongs to the renamed category.
    renamed = client.patch(
        f"/api/v1/accounting-categories/{original['id']}",
        headers=manager,
        json={"name": "Business travel"},
    )
    assert renamed.status_code == 200, renamed.text
    newcomer = _category(manager, code="EXP-005", name="Travel", chart_account_id=account["id"])

    refused = client.put(
        "/api/v1/expenses/policy-limits/Travel",
        headers=manager,
        json={"max_amount_minor": 99_000_00},
    )
    assert refused.status_code == 400
    assert "belongs to a different expense category" in refused.json()["detail"]
    refused_delete = client.delete("/api/v1/expenses/policy-limits/Travel", headers=manager)
    assert refused_delete.status_code == 400
    # The newcomer can't take a limit while the old one still holds the name.
    newcomer_limit = client.put(
        f"/api/v1/expenses/policy-limits/categories/{newcomer['id']}",
        headers=manager,
        json={"max_amount_minor": 5_000_00},
    )
    assert newcomer_limit.status_code == 400
    assert "still named 'Travel'" in newcomer_limit.json()["detail"]

    # Through the renamed category's own name the limit can still be changed.
    by_new_name = client.put(
        "/api/v1/expenses/policy-limits/Business travel",
        headers=manager,
        json={"max_amount_minor": 12_000_00},
    )
    assert by_new_name.status_code == 200, by_new_name.text
    assert by_new_name.json()["id"] == limit.json()["id"]
    assert by_new_name.json()["accounting_category_id"] == original["id"]
    listed = client.get("/api/v1/expenses/policy-limits", headers=manager).json()
    assert [(row["id"], row["max_amount_minor"]) for row in listed] == [
        (limit.json()["id"], 12_000_00)
    ]


def test_text_limits_from_before_categories_keep_capping_claims() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)

    # No categories yet: limits are set by text, as before.
    legacy = client.put(
        "/api/v1/expenses/policy-limits/Travel",
        headers=manager,
        json={"max_amount_minor": 10_000_00},
    )
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["accounting_category_id"] is None
    assert _claim(employee, 15_000_00, category="Travel").status_code == 400

    account = _expense_account(manager, "Travel expense")
    travel = _category(manager, code="EXP-004", name="Travel", chart_account_id=account["id"])

    # The unlinked limit with the category's exact name still caps claims
    # filed under the category ...
    assert _claim(employee, 15_000_00, accounting_category_id=travel["id"]).status_code == 400

    # ... and setting the category's limit adopts it rather than adding one.
    adopted = client.put(
        f"/api/v1/expenses/policy-limits/categories/{travel['id']}",
        headers=manager,
        json={"max_amount_minor": 20_000_00},
    )
    assert adopted.status_code == 200, adopted.text
    assert adopted.json()["id"] == legacy.json()["id"]
    assert adopted.json()["accounting_category_id"] == travel["id"]
    assert _claim(employee, 15_000_00, accounting_category_id=travel["id"]).status_code == 201


def test_auditor_cannot_change_category_limits() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    account = _expense_account(manager, "Travel expense")
    travel = _category(manager, code="EXP-004", name="Travel", chart_account_id=account["id"])
    email = f"expense-categories-auditor-{uuid.uuid4()}@example.com"
    auditor_id = create_account_with_membership(org_id, Role.AUDITOR, email=email)
    auditor = auth_headers(login_with_mfa(auditor_id, email, Role.AUDITOR)["access_token"])

    path = f"/api/v1/expenses/policy-limits/categories/{travel['id']}"
    assert client.put(path, headers=auditor, json={"max_amount_minor": 1_000_00}).status_code == 403
    assert client.delete(path, headers=auditor).status_code == 403
