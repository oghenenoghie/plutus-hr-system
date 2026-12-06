import uuid

from sqlalchemy import text

from app.core.db import get_session_factory
from app.domain.permissions import Permission
from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    get_membership_id,
    login,
)


def test_accounting_access_honours_permission_overrides() -> None:
    org_id = create_org()
    admin_email = f"accounting-permission-admin-{uuid.uuid4()}@example.com"
    manager_email = f"accounting-permission-manager-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    manager_id = create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    admin_headers = auth_headers(login(admin_email)["access_token"])
    manager_headers = auth_headers(login(manager_email)["access_token"])
    membership_id = get_membership_id(org_id, manager_id)

    denied = client.get("/api/v1/chart-of-accounts", headers=manager_headers)
    assert denied.status_code == 403

    granted = client.put(
        f"/api/v1/memberships/{membership_id}/permissions/override",
        headers=admin_headers,
        json={"permission": "accounting.manage", "granted": True},
    )
    assert granted.status_code == 200, granted.text
    allowed = client.get("/api/v1/chart-of-accounts", headers=manager_headers)
    assert allowed.status_code == 200, allowed.text

    revoked = client.put(
        f"/api/v1/memberships/{membership_id}/permissions/override",
        headers=admin_headers,
        json={"permission": "accounting.manage", "granted": False},
    )
    assert revoked.status_code == 200, revoked.text
    denied_again = client.get("/api/v1/chart-of-accounts", headers=manager_headers)
    assert denied_again.status_code == 403


def _override(
    admin_headers: dict[str, str], membership_id: uuid.UUID, permission: str, granted: bool
) -> None:
    response = client.put(
        f"/api/v1/memberships/{membership_id}/permissions/override",
        headers=admin_headers,
        json={"permission": permission, "granted": granted},
    )
    assert response.status_code == 200, response.text


def test_override_grants_a_converted_permission_to_a_role_without_it() -> None:
    # Accounting periods were readable only by admin, payroll manager,
    # accountant and auditor. Granting accounting.view lets one HR manager in
    # without opening anything gated by another key.
    org_id = create_org()
    admin_email = f"grant-converted-admin-{uuid.uuid4()}@example.com"
    hr_email = f"grant-converted-hr-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    hr_id = create_account_with_membership(org_id, Role.HR_MANAGER, email=hr_email)
    admin_headers = auth_headers(login(admin_email)["access_token"])
    hr_headers = auth_headers(login(hr_email)["access_token"])

    assert client.get("/api/v1/accounting-periods", headers=hr_headers).status_code == 403

    _override(admin_headers, get_membership_id(org_id, hr_id), "accounting.view", True)

    allowed = client.get("/api/v1/accounting-periods", headers=hr_headers)
    assert allowed.status_code == 200, allowed.text
    assert client.get("/api/v1/budgets", headers=hr_headers).status_code == 403


def test_override_revokes_payables_and_receivables_permissions_independently() -> None:
    # Bills and vendors use accounting.payables.manage; invoices and customers
    # use accounting.receivables.manage. Overrides must separate the two sides.
    org_id = create_org()
    admin_email = f"revoke-converted-admin-{uuid.uuid4()}@example.com"
    pm_email = f"revoke-converted-pm-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    pm_id = create_account_with_membership(org_id, Role.PAYROLL_MANAGER, email=pm_email)
    admin_headers = auth_headers(login(admin_email)["access_token"])
    pm_headers = auth_headers(login(pm_email)["access_token"])
    membership_id = get_membership_id(org_id, pm_id)

    assert client.get("/api/v1/vendors", headers=pm_headers).status_code == 200
    assert client.get("/api/v1/bills", headers=pm_headers).status_code == 200
    assert client.get("/api/v1/customers", headers=pm_headers).status_code == 200
    assert client.get("/api/v1/invoices", headers=pm_headers).status_code == 200

    _override(admin_headers, membership_id, "accounting.payables.manage", False)

    denied_vendors = client.get("/api/v1/vendors", headers=pm_headers)
    assert denied_vendors.status_code == 403
    assert denied_vendors.json()["detail"] == "requires permission: accounting.payables.manage"
    assert (
        client.post("/api/v1/vendors", headers=pm_headers, json={"name": "Blocked Ltd"}).status_code
        == 403
    )
    assert client.get("/api/v1/bills", headers=pm_headers).status_code == 403
    assert client.get("/api/v1/customers", headers=pm_headers).status_code == 200
    assert client.get("/api/v1/invoices", headers=pm_headers).status_code == 200

    cleared_payables = client.delete(
        f"/api/v1/memberships/{membership_id}/permissions/override/accounting.payables.manage",
        headers=admin_headers,
    )
    assert cleared_payables.status_code == 200, cleared_payables.text
    assert client.get("/api/v1/vendors", headers=pm_headers).status_code == 200
    assert client.get("/api/v1/bills", headers=pm_headers).status_code == 200

    _override(admin_headers, membership_id, "accounting.receivables.manage", False)
    assert client.get("/api/v1/customers", headers=pm_headers).status_code == 403
    assert client.get("/api/v1/invoices", headers=pm_headers).status_code == 403
    assert client.get("/api/v1/vendors", headers=pm_headers).status_code == 200

    cleared_receivables = client.delete(
        f"/api/v1/memberships/{membership_id}/permissions/override/accounting.receivables.manage",
        headers=admin_headers,
    )
    assert cleared_receivables.status_code == 200, cleared_receivables.text
    assert client.get("/api/v1/customers", headers=pm_headers).status_code == 200
    assert client.get("/api/v1/invoices", headers=pm_headers).status_code == 200


def test_every_permission_can_be_stored_as_an_override() -> None:
    # An override is stored in a PostgreSQL enum, so a permission added in
    # code without a migration can't be granted or revoked.
    session = get_session_factory()()
    try:
        stored = set(
            session.scalars(
                text("SELECT unnest(enum_range(NULL::membership_permission_override_permission))")
            )
        )
    finally:
        session.close()
    assert {permission.value for permission in Permission} <= stored


def test_accounting_categories_are_readable_but_only_settings_managers_can_change_them() -> None:
    org_id = create_org()
    admin_email = f"category-permission-admin-{uuid.uuid4()}@example.com"
    pm_email = f"category-permission-pm-{uuid.uuid4()}@example.com"
    create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    create_account_with_membership(org_id, Role.PAYROLL_MANAGER, email=pm_email)
    admin_headers = auth_headers(login(admin_email)["access_token"])
    pm_headers = auth_headers(login(pm_email)["access_token"])

    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=admin_headers)
    assert seeded.status_code == 200, seeded.text
    accounts = client.get("/api/v1/chart-of-accounts", headers=admin_headers)
    assert accounts.status_code == 200, accounts.text
    expense = next(
        account for account in accounts.json() if account["code"] == "contractor_expense"
    )

    assert client.get("/api/v1/accounting-categories", headers=pm_headers).status_code == 200
    denied_create = client.post(
        "/api/v1/accounting-categories",
        headers=pm_headers,
        json={
            "category_type": "expenditure",
            "code": "EXP-PERMISSION-TEST",
            "name": "Permission test",
            "chart_account_id": expense["id"],
        },
    )
    assert denied_create.status_code == 403
    assert denied_create.json()["detail"] == "requires permission: accounting.settings.manage"

    created = client.post(
        "/api/v1/accounting-categories",
        headers=admin_headers,
        json={
            "category_type": "expenditure",
            "code": "EXP-PERMISSION-TEST",
            "name": "Permission test",
            "chart_account_id": expense["id"],
        },
    )
    assert created.status_code == 201, created.text
    denied_update = client.patch(
        f"/api/v1/accounting-categories/{created.json()['id']}",
        headers=pm_headers,
        json={"name": "Should not be changed"},
    )
    assert denied_update.status_code == 403
    assert denied_update.json()["detail"] == "requires permission: accounting.settings.manage"
