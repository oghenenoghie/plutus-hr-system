import uuid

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
