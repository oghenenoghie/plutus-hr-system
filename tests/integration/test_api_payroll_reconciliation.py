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

    suggestions = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-match-suggestions",
        headers=headers,
    )
    assert suggestions.status_code == 200, suggestions.text
    candidates = suggestions.json()
    assert len(candidates) == 1
    assert candidates[0]["payslip_id"] == payslip["id"]
    assert candidates[0]["exact_amount_match"] is True
    assert candidates[0]["confidence_score"] == 110
    assert "employee number in bank description" in candidates[0]["evidence"]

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


def test_payroll_reconciliation_exception_can_be_resolved_with_audit_note() -> None:
    org_id = create_org()
    email = "payroll-exception-resolution@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text

    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0199887766",
            "account_name": "Payroll Exceptions Account",
            "chart_account_code": "cash",
        },
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-02",
            "description": "Payroll transfer awaiting allocation",
            "amount_minor": -125000,
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]
    classified = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/classify-payroll",
        headers=headers,
    )
    assert classified.status_code == 200, classified.text

    refreshed = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-exceptions/refresh",
        headers=headers,
    )
    assert refreshed.status_code == 200, refreshed.text
    listed = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-exceptions",
        headers=headers,
    )
    assert listed.status_code == 200, listed.text
    exceptions = listed.json()
    assert len(exceptions) == 1
    exception = exceptions[0]
    assert exception["exception_type"] == "unallocated_statement_balance"
    assert exception["amount_minor"] == 125000
    assert exception["status"] == "open"

    resolved = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-exceptions/{exception['id']}/resolve",
        headers=headers,
        json={"resolution_note": "Verified payment against approved payroll evidence."},
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_by"] == str(account_id)
    assert (
        resolved.json()["resolution_note"] == "Verified payment against approved payroll evidence."
    )

    repeated = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-exceptions/{exception['id']}/resolve",
        headers=headers,
        json={"resolution_note": "Trying to resolve it again."},
    )
    assert repeated.status_code == 400

    audit_history = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-audit-history",
        headers=headers,
    )
    assert audit_history.status_code == 200, audit_history.text
    audit_events = audit_history.json()
    audit_actions = {entry["action"] for entry in audit_events}
    assert "payroll_reconciliation.statement_line_classified" in audit_actions
    assert "payroll_reconciliation.exception_resolved" in audit_actions
    assert all(entry["event_metadata"]["bank_account_id"] == bank_id for entry in audit_events)

    operations = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operations-report",
        headers=headers,
    )
    assert operations.status_code == 200, operations.text
    report = operations.json()
    assert report["payroll_statement_line_count"] == 1
    assert report["payroll_debit_minor"] == 125000
    assert report["allocated_minor"] == 0
    assert report["outstanding_minor"] == 125000
    assert report["open_exception_count"] == 0
    assert report["resolved_exception_count"] == 1
    assert report["resolved_exception_amount_minor"] == 125000

    operations_export = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operations-report/export",
        headers=headers,
    )
    assert operations_export.status_code == 200, operations_export.text
    assert "outstanding_minor,125000" in operations_export.text


def test_payroll_operational_report_is_date_scoped_and_exports_csv() -> None:
    org_id = create_org()
    email = "payroll-operational-report@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0112233499",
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
            "description": "=Payroll batch 001",
            "amount_minor": -125_000,
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]
    classified = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/classify-payroll",
        headers=headers,
    )
    assert classified.status_code == 200, classified.text

    report = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report",
        headers=headers,
        params={"start_date": "2026-12-01", "end_date": "2026-12-31"},
    )
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["statement_line_count"] == 1
    assert body["unmatched_line_count"] == 1
    assert body["partially_settled_line_count"] == 0
    assert body["statement_amount_minor"] == 125_000
    assert body["allocated_minor"] == 0
    assert body["unallocated_minor"] == 125_000
    assert body["lines"][0]["settlement_status"] == "unmatched"

    outside_range = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report",
        headers=headers,
        params={"start_date": "2026-12-02", "end_date": "2026-12-31"},
    )
    assert outside_range.status_code == 200, outside_range.text
    assert outside_range.json()["statement_line_count"] == 0

    invalid_range = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report",
        headers=headers,
        params={"start_date": "2026-12-31", "end_date": "2026-12-01"},
    )
    assert invalid_range.status_code == 422

    exported = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report/export",
        headers=headers,
        params={"start_date": "2026-12-01", "end_date": "2026-12-31"},
    )
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert "'=Payroll batch 001" in exported.text


def test_payroll_allocations_are_required_to_close_bank_reconciliation_session() -> None:
    org_id = create_org()
    email = "payroll-closeout-integrity@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    create_employee(org_id, employee_number="PAY-CLOSE-001")
    run = create_and_lock_pay_run(headers)
    payslip = client.get(f"/api/v1/pay-runs/{run['id']}/payslips", headers=headers).json()[0]
    net_minor = payslip["net_minor"]
    assert net_minor > 1

    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0199000011",
            "account_name": "Payroll Closeout Account",
            "chart_account_code": "cash",
        },
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-02",
            "description": "Payroll transfer PAY-CLOSE-001",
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

    reconciliation = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/reconciliation-sessions",
        headers=headers,
        json={
            "statement_start_date": "2026-12-02",
            "statement_end_date": "2026-12-02",
            "opening_balance_minor": 0,
            "closing_balance_minor": -net_minor,
        },
    )
    assert reconciliation.status_code == 201, reconciliation.text
    session_id = reconciliation.json()["id"]

    partial = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": net_minor // 2},
    )
    assert partial.status_code == 201, partial.text

    incomplete = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert incomplete.status_code == 400, incomplete.text
    assert "remain unmatched" in incomplete.json()["detail"]

    remainder = net_minor - (net_minor // 2)
    completed_allocation = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": remainder},
    )
    assert completed_allocation.status_code == 201, completed_allocation.text

    completed = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"


def test_payroll_operational_report_is_date_scoped_and_exports_csv() -> None:
    org_id = create_org()
    email = "payroll-operational-report@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0112233499",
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
            "description": "=Payroll batch 001",
            "amount_minor": -125_000,
        },
    )
    assert line.status_code == 201, line.text
    line_id = line.json()["id"]
    classified = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/classify-payroll",
        headers=headers,
    )
    assert classified.status_code == 200, classified.text

    report = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report",
        headers=headers,
        params={"start_date": "2026-12-01", "end_date": "2026-12-31"},
    )
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["statement_line_count"] == 1
    assert body["unmatched_line_count"] == 1
    assert body["partially_settled_line_count"] == 0
    assert body["statement_amount_minor"] == 125_000
    assert body["allocated_minor"] == 0
    assert body["unallocated_minor"] == 125_000
    assert body["lines"][0]["settlement_status"] == "unmatched"

    outside_range = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report",
        headers=headers,
        params={"start_date": "2026-12-02", "end_date": "2026-12-31"},
    )
    assert outside_range.status_code == 200, outside_range.text
    assert outside_range.json()["statement_line_count"] == 0

    invalid_range = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report",
        headers=headers,
        params={"start_date": "2026-12-31", "end_date": "2026-12-01"},
    )
    assert invalid_range.status_code == 422

    exported = client.get(
        f"/api/v1/company-bank-accounts/{bank_id}/payroll-operational-report/export",
        headers=headers,
        params={"start_date": "2026-12-01", "end_date": "2026-12-31"},
    )
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert "'=Payroll batch 001" in exported.text


def test_payroll_allocations_are_required_to_close_bank_reconciliation_session() -> None:
    org_id = create_org()
    email = "payroll-closeout-integrity@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    create_employee(org_id, employee_number="PAY-CLOSE-001")
    run = create_and_lock_pay_run(headers)
    payslip = client.get(f"/api/v1/pay-runs/{run['id']}/payslips", headers=headers).json()[0]
    net_minor = payslip["net_minor"]
    assert net_minor > 1

    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=headers,
        json={
            "bank_name": "Zenith Bank",
            "account_number": "0199000011",
            "account_name": "Payroll Closeout Account",
            "chart_account_code": "cash",
        },
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["id"]
    line = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines",
        headers=headers,
        json={
            "statement_date": "2026-12-02",
            "description": "Payroll transfer PAY-CLOSE-001",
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

    reconciliation = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/reconciliation-sessions",
        headers=headers,
        json={
            "statement_start_date": "2026-12-02",
            "statement_end_date": "2026-12-02",
            "opening_balance_minor": 0,
            "closing_balance_minor": -net_minor,
        },
    )
    assert reconciliation.status_code == 201, reconciliation.text
    session_id = reconciliation.json()["id"]

    partial = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": net_minor // 2},
    )
    assert partial.status_code == 201, partial.text

    incomplete = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert incomplete.status_code == 400, incomplete.text
    assert "remain unmatched" in incomplete.json()["detail"]

    remainder = net_minor - (net_minor // 2)
    completed_allocation = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/statement-lines/{line_id}/payroll-allocations",
        headers=headers,
        json={"payslip_id": payslip["id"], "allocated_minor": remainder},
    )
    assert completed_allocation.status_code == 201, completed_allocation.text

    completed = client.post(
        f"/api/v1/company-bank-accounts/{bank_id}/reconciliation-sessions/{session_id}/complete",
        headers=headers,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
