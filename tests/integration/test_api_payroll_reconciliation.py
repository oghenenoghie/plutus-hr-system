from app.models import Role
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_and_lock_pay_run,
    create_employee,
    create_org,
    login_with_mfa,
)


def test_payroll_statement_allocations_support_partial_settlement_and_prevent_overpayment() -> None:
    org_id = create_org()
    email = "payroll-reconcile-partial@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    create_employee(org_id, employee_number="PAY-REC-001")
    run = create_and_lock_pay_run(headers)
    payslip = client.get(f"/api/v1/pay-runs/{run['id']}/payslips", headers=headers).json()[0]
    net_minor = payslip["net_minor"]
    assert net_minor > 1

    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0112233445",
            "account_name": "Payroll Operating Account",
            "chart_account_code": "cash",
        },
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-01",
            "description": "Payroll transfer PAY-REC-001",
            "amount_minor": -net_minor,
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]

    classified = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/classify-payroll",
        headers=headers,
    )
    assert classified.status_code == 200, classified.text
    assert classified.json()["is_payroll"] is True

    first_amount = net_minor // 2
    first = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": first_amount},
    )
    assert first.status_code == 201, first.text
    assert first.json()["allocated_minor"] == first_amount

    overpayment = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": net_minor},
    )
    assert overpayment.status_code == 400
    assert (
        "unallocated statement amount" in overpayment.json()["detail"]
        or "outstanding net amount" in overpayment.json()["detail"]
    )

    remaining = net_minor - first_amount
    second = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": remaining},
    )
    assert second.status_code == 201, second.text

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-reconciliation",
        headers=headers,
    )
    assert summary.status_code == 200, summary.text
    body = summary.json()
    assert body["allocated_minor"] == net_minor
    assert body["unallocated_minor"] == 0
    assert body["payroll_statement_line_count"] == 1
    assert body["lines"][0]["allocations"] and len(body["lines"][0]["allocations"]) == 2


def test_payroll_reconciliation_does_not_expose_unclassified_bank_debits() -> None:
    org_id = create_org()
    email = "payroll-reconcile-classification@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Access Bank",
            "account_number": "0112233446",
            "account_name": "Operating Account",
            "chart_account_code": "cash",
        },
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-01",
            "description": "Supplier payment",
            "amount_minor": -100_000,
        },
    )
    assert line.status_code == 201, line.text

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-reconciliation",
        headers=headers,
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["statement_line_count"] == 0
    assert summary.json()["unallocated_minor"] == 0


def test_payroll_auto_match_requires_unique_employee_reference_and_exact_net_amount() -> None:
    org_id = create_org()
    email = "payroll-reconcile-auto-match@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    create_employee(org_id, employee_number="PAY-AUTO-001")
    run = create_and_lock_pay_run(headers)
    payslip = client.get(f"/api/v1/pay-runs/{run['id']}/payslips", headers=headers).json()[0]
    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "GTBank",
            "account_number": "0112233447",
            "account_name": "Payroll Account",
            "chart_account_code": "cash",
        },
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-01",
            "description": "Salary payment PAY-AUTO-001",
            "amount_minor": -payslip["net_minor"],
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]
    classified = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/classify-payroll",
        headers=headers,
    )
    assert classified.status_code == 200, classified.text

    result = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-reconciliation/auto-match",
        headers=headers,
    )
    assert result.status_code == 200, result.text
    assert result.json() == {"matched": 1, "ambiguous": 0, "unmatched": 0}

    summary = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-reconciliation",
        headers=headers,
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["allocated_minor"] == payslip["net_minor"]
    assert summary.json()["unallocated_minor"] == 0
