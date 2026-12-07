"""Nobody approves a request made for themselves. An admin is the one
exception, and decides the requests of the payroll managers and accountants
who would otherwise have been their own approvers."""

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


def _staff(
    org_id: uuid.UUID, role: Role, email: str, employee_number: str
) -> tuple[dict[str, str], uuid.UUID]:
    """A login with the given role and its own employee record."""
    account_id = create_account_with_membership(org_id, role, email=email)
    employee_id = create_employee(org_id, account_id=account_id, employee_number=employee_number)
    tokens = login_with_mfa(account_id, email, role)
    return auth_headers(tokens["access_token"]), employee_id


def _submit_expense(headers: dict[str, str]) -> str:
    response = client.post(
        "/api/v1/expenses/me",
        headers=headers,
        json={
            "category": "travel",
            "description": "Client visit taxi fare",
            "amount_minor": 5000,
            "expense_date": "2026-01-15",
        },
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def test_payroll_manager_cannot_decide_their_own_expense_and_an_admin_can() -> None:
    org_id = create_org()
    manager_headers, _ = _staff(org_id, Role.PAYROLL_MANAGER, "own-expense-pm@example.com", "E-1")
    admin_headers, _ = _staff(org_id, Role.ADMIN, "own-expense-admin@example.com", "E-2")
    expense_id = _submit_expense(manager_headers)

    for decision in ("approve", "reject"):
        refused = client.post(f"/api/v1/expenses/{expense_id}/{decision}", headers=manager_headers)
        assert refused.status_code == 403, refused.text
        assert "own request" in refused.json()["detail"]

    approved = client.post(f"/api/v1/expenses/{expense_id}/approve", headers=admin_headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"


def test_accountant_cannot_approve_their_own_loan_and_an_admin_can() -> None:
    org_id = create_org()
    accountant_headers, _ = _staff(org_id, Role.ACCOUNTANT, "own-loan-acc@example.com", "E-1")
    admin_headers, _ = _staff(org_id, Role.ADMIN, "own-loan-admin@example.com", "E-2")
    loan = client.post(
        "/api/v1/loans/me",
        headers=accountant_headers,
        json={"principal_minor": 100000, "num_installments": 10, "start_date": "2026-02-01"},
    )
    assert loan.status_code == 201, loan.text
    loan_id = loan.json()["id"]

    refused = client.post(f"/api/v1/loans/{loan_id}/approve", headers=accountant_headers)
    assert refused.status_code == 403, refused.text

    approved = client.post(f"/api/v1/loans/{loan_id}/approve", headers=admin_headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "active"


def test_another_payroll_manager_can_still_decide_a_colleagues_claim() -> None:
    org_id = create_org()
    claimant_headers, _ = _staff(org_id, Role.PAYROLL_MANAGER, "peer-claim-a@example.com", "E-1")
    peer_headers, _ = _staff(org_id, Role.PAYROLL_MANAGER, "peer-claim-b@example.com", "E-2")
    expense_id = _submit_expense(claimant_headers)

    approved = client.post(f"/api/v1/expenses/{expense_id}/approve", headers=peer_headers)
    assert approved.status_code == 200, approved.text


def test_an_admin_may_approve_their_own_expense() -> None:
    # A one-person install (the desktop app's usual case) has only its
    # owner, an admin, to approve anything.
    org_id = create_org()
    admin_headers, _ = _staff(org_id, Role.ADMIN, "owner-admin@example.com", "E-1")
    expense_id = _submit_expense(admin_headers)

    approved = client.post(f"/api/v1/expenses/{expense_id}/approve", headers=admin_headers)
    assert approved.status_code == 200, approved.text


def test_admin_decides_a_configured_step_the_requester_would_have_decided() -> None:
    org_id = create_org()
    admin_headers, _ = _staff(org_id, Role.ADMIN, "step-admin@example.com", "E-1")
    manager_headers, _ = _staff(org_id, Role.PAYROLL_MANAGER, "step-pm@example.com", "E-2")
    configured = client.put(
        "/api/v1/approval-workflow-steps/expense",
        headers=admin_headers,
        json=[{"eligibility_type": "role", "eligible_role": "payroll_manager"}],
    )
    assert configured.status_code == 200, configured.text

    # The only payroll manager's own claim goes to the admin.
    own_claim = _submit_expense(manager_headers)
    refused = client.post(f"/api/v1/expenses/{own_claim}/approve", headers=manager_headers)
    assert refused.status_code == 403, refused.text
    approved = client.post(f"/api/v1/expenses/{own_claim}/approve", headers=admin_headers)
    assert approved.status_code == 200, approved.text

    # An ordinary employee's claim still follows the configured step: the
    # payroll manager decides it and the admin, whom the step doesn't name,
    # does not.
    email = "step-employee@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    create_employee(org_id, account_id=account_id, employee_number="E-3")
    employee_claim = _submit_expense(auth_headers(login(email)["access_token"]))
    not_named = client.post(f"/api/v1/expenses/{employee_claim}/approve", headers=admin_headers)
    assert not_named.status_code == 403, not_named.text
    named = client.post(f"/api/v1/expenses/{employee_claim}/approve", headers=manager_headers)
    assert named.status_code == 200, named.text


def test_payroll_manager_cannot_decide_their_own_overtime_and_an_admin_can() -> None:
    org_id = create_org()
    manager_headers, _ = _staff(org_id, Role.PAYROLL_MANAGER, "own-ot-pm@example.com", "E-1")
    admin_headers, _ = _staff(org_id, Role.ADMIN, "own-ot-admin@example.com", "E-2")
    overtime = client.post(
        "/api/v1/overtime/me",
        headers=manager_headers,
        json={
            "work_date": "2026-01-15",
            "hours": "3",
            "rate_multiplier": "1.5",
            "amount_minor": 450000,
        },
    )
    assert overtime.status_code == 201, overtime.text
    overtime_id = overtime.json()["id"]

    refused = client.post(f"/api/v1/overtime/{overtime_id}/approve", headers=manager_headers)
    assert refused.status_code == 403, refused.text
    assert "own overtime" in refused.json()["detail"]

    approved = client.post(f"/api/v1/overtime/{overtime_id}/approve", headers=admin_headers)
    assert approved.status_code == 200, approved.text
