import csv
import io
import uuid
from datetime import UTC, datetime

from app.core.db import tenant_session
from app.models import Role
from app.models.approval import (
    ApprovalDecisionType,
    ApprovalInstance,
    ApprovalInstanceDecision,
    ApprovalInstanceStatus,
    ApprovalRequestType,
)
from app.models.audit_log import AuditLog
from app.models.manual_journal_draft import ManualJournalDraft
from app.services.posting import today_lagos
from app.services.segregation_of_duties import CHECKS
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_and_lock_pay_run,
    create_employee,
    create_org,
    login,
    login_with_mfa,
)

REPORT = "/api/v1/reports/segregation-of-duties"


def _login(org_id: uuid.UUID, role: Role, email: str) -> tuple[uuid.UUID, dict[str, str]]:
    account_id = create_account_with_membership(org_id, role, email=email)
    tokens = login_with_mfa(account_id, email, role)
    return account_id, auth_headers(tokens["access_token"])


def _seeded_admin(email: str) -> tuple[uuid.UUID, uuid.UUID, dict[str, str]]:
    org_id = create_org()
    account_id, headers = _login(org_id, Role.ADMIN, email)
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return org_id, account_id, headers


def _report(headers: dict[str, str], **params: str) -> dict:
    response = client.get(REPORT, headers=headers, params=params)
    assert response.status_code == 200, response.text
    body: dict = response.json()
    return body


def _found(report: dict) -> set[tuple[str, str]]:
    return {(finding["rule"], finding["entity_id"]) for finding in report["findings"]}


def _bill(headers: dict[str, str], vendor_id: str, number: str) -> str:
    bill = client.post(
        "/api/v1/bills",
        headers=headers,
        json={
            "vendor_id": vendor_id,
            "bill_number": number,
            "bill_date": today_lagos().isoformat(),
            "due_date": today_lagos().isoformat(),
            "expense_account_code": "contractor_expense",
            "amount_minor": 40_000_00,
        },
    )
    assert bill.status_code == 201, bill.text
    bill_id: str = bill.json()["id"]
    return bill_id


def test_a_bill_entered_approved_and_paid_by_one_person_is_listed_for_each_pair() -> None:
    org_id, admin_id, admin = _seeded_admin("sod-bills-admin@example.com")
    _accountant_id, accountant = _login(org_id, Role.ACCOUNTANT, "sod-bills-acct@example.com")
    vendor_id = client.post("/api/v1/vendors", headers=admin, json={"name": "SoD Vendor"}).json()[
        "id"
    ]

    # One person does everything.
    solo = _bill(admin, vendor_id, "SOD-1")
    assert client.post(f"/api/v1/bills/{solo}/approve", headers=admin).status_code == 200
    paid = client.post(f"/api/v1/bills/{solo}/pay", headers=admin, json={"amount_minor": 40_000_00})
    assert paid.status_code == 200, paid.text

    # Entered by one person, approved and paid by another: no conflict
    # between entering and approving, but approving and paying is one.
    split = _bill(admin, vendor_id, "SOD-2")
    assert client.post(f"/api/v1/bills/{split}/approve", headers=accountant).status_code == 200
    paid = client.post(
        f"/api/v1/bills/{split}/pay", headers=accountant, json={"amount_minor": 40_000_00}
    )
    assert paid.status_code == 200, paid.text

    report = _report(admin)
    assert _found(report) == {
        ("bill_entered_and_approved", solo),
        ("bill_approved_and_paid", solo),
        ("bill_approved_and_paid", split),
    }
    entered_and_approved = next(
        f for f in report["findings"] if f["rule"] == "bill_entered_and_approved"
    )
    assert entered_and_approved["reference"] == "SOD-1"
    assert entered_and_approved["account_id"] == str(admin_id)
    assert entered_and_approved["account_email"] == "sod-bills-admin@example.com"
    assert entered_and_approved["first_step"] == "entered the bill"
    assert entered_and_approved["second_step"] == "approved it"
    assert entered_and_approved["first_step_at"] <= entered_and_approved["second_step_at"]
    counts = {check["rule"]: check["finding_count"] for check in report["checks"]}
    assert counts["bill_entered_and_approved"] == 1
    assert counts["bill_approved_and_paid"] == 2
    assert counts["pay_run_prepared_and_locked"] == 0

    # Another organisation sees none of it.
    _other_org, _other_admin, other = _seeded_admin("sod-bills-other@example.com")
    assert _report(other)["findings"] == []


def test_an_expense_claim_or_loan_approved_by_the_claimant_is_listed() -> None:
    org_id, admin_id, admin = _seeded_admin("sod-claims-admin@example.com")
    # The admin is also an employee, so can claim through self-service.
    create_employee(org_id, account_id=admin_id, employee_number="SOD-ADMIN")
    staff_email = "sod-claims-staff@example.com"
    staff_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=staff_email)
    create_employee(org_id, account_id=staff_id, employee_number="SOD-STAFF")
    staff = auth_headers(login(staff_email)["access_token"])

    own_claim = client.post(
        "/api/v1/expenses/me",
        headers=admin,
        json={
            "category": "travel",
            "description": "Airport taxi",
            "amount_minor": 12_500_00,
            "expense_date": today_lagos().isoformat(),
        },
    ).json()["id"]
    assert client.post(f"/api/v1/expenses/{own_claim}/approve", headers=admin).status_code == 200

    # Someone else's claim approved by the admin is fine.
    staff_claim = client.post(
        "/api/v1/expenses/me",
        headers=staff,
        json={
            "category": "travel",
            "description": "Bus fare",
            "amount_minor": 2_000_00,
            "expense_date": today_lagos().isoformat(),
        },
    ).json()["id"]
    assert client.post(f"/api/v1/expenses/{staff_claim}/approve", headers=admin).status_code == 200

    own_loan = client.post(
        "/api/v1/loans/me",
        headers=admin,
        json={"principal_minor": 90_000_00, "num_installments": 3, "start_date": "2026-01-01"},
    )
    assert own_loan.status_code == 201, own_loan.text
    loan_id = own_loan.json()["id"]
    assert client.post(f"/api/v1/loans/{loan_id}/approve", headers=admin).status_code == 200
    disbursed = client.post(f"/api/v1/loans/{loan_id}/disburse", headers=admin)
    assert disbursed.status_code == 200, disbursed.text

    report = _report(admin)
    assert _found(report) == {
        ("expense_approved_by_claimant", own_claim),
        ("loan_approved_by_borrower", loan_id),
        ("loan_approved_and_disbursed", loan_id),
    }
    references = {f["rule"]: f["reference"] for f in report["findings"]}
    assert references["expense_approved_by_claimant"] == "Test Employee: Airport taxi (12,500.00)"
    assert references["loan_approved_by_borrower"] == "Test Employee: loan of 90,000.00"

    # Reimbursing a claim you approved is a second conflict.
    reimbursed = client.post(f"/api/v1/expenses/{staff_claim}/reimburse", headers=admin)
    assert reimbursed.status_code == 200, reimbursed.text
    assert ("expense_approved_and_reimbursed", staff_claim) in _found(_report(admin))


def test_a_pay_run_prepared_locked_and_paid_by_one_person_is_listed() -> None:
    org_id, _admin_id, admin = _seeded_admin("sod-payroll-admin@example.com")
    create_employee(org_id, employee_number="SOD-PR-1")
    run = create_and_lock_pay_run(admin)
    paid = client.post(f"/api/v1/pay-runs/{run['id']}/mark-paid", headers=admin)
    assert paid.status_code == 200, paid.text

    report = _report(admin)
    assert _found(report) == {
        ("pay_run_prepared_and_locked", run["id"]),
        ("pay_run_locked_and_paid", run["id"]),
    }
    assert {f["reference"] for f in report["findings"]} == {"Pay run 2026-01-01 to 2026-01-31"}


def test_a_bank_reconciliation_started_and_closed_by_one_person_is_listed() -> None:
    org_id, _admin_id, admin = _seeded_admin("sod-recon-admin@example.com")
    _accountant_id, accountant = _login(org_id, Role.ACCOUNTANT, "sod-recon-acct@example.com")
    bank = client.post(
        "/api/v1/company-bank-accounts",
        headers=admin,
        json={
            "bank_name": "Test Bank",
            "account_number": "1122334455",
            "account_name": "SoD Reconciliation",
            "chart_account_code": "cash",
        },
    ).json()

    def reconcile(start: str, end: str, closer: dict[str, str]) -> str:
        sessions = f"/api/v1/company-bank-accounts/{bank['id']}/reconciliation-sessions"
        created = client.post(
            sessions,
            headers=admin,
            json={
                "statement_start_date": start,
                "statement_end_date": end,
                "opening_balance_minor": 0,
                "closing_balance_minor": 0,
            },
        )
        assert created.status_code == 201, created.text
        session_id: str = created.json()["id"]
        completed = client.post(f"{sessions}/{session_id}/complete", headers=closer)
        assert completed.status_code == 200, completed.text
        return session_id

    solo = reconcile("2026-09-01", "2026-09-30", admin)
    reconcile("2026-10-01", "2026-10-31", accountant)

    report = _report(admin)
    assert _found(report) == {("bank_reconciliation_prepared_and_closed", solo)}
    assert report["findings"][0]["reference"] == "Statement 2026-09-01 to 2026-09-30"


def test_a_manual_journal_cannot_be_self_approved_but_an_older_one_is_still_reported() -> None:
    org_id, admin_id, admin = _seeded_admin("sod-journal-admin@example.com")
    _checker_id, checker = _login(org_id, Role.ACCOUNTANT, "sod-journal-checker@example.com")
    lines = [
        {"account_code": "cash", "debit_minor": 10_000_00},
        {"account_code": "revenue", "credit_minor": 10_000_00},
    ]
    draft = client.post(
        "/api/v1/general-ledger/journal-drafts",
        headers=admin,
        json={
            "entry_date": today_lagos().isoformat(),
            "description": "Maker-checker journal",
            "lines": lines,
        },
    )
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["id"]
    refused = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft_id}/approve", headers=admin
    )
    assert refused.status_code == 403
    approved = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft_id}/approve", headers=checker
    )
    assert approved.status_code == 200, approved.text
    assert _report(admin)["findings"] == []

    # A draft approved by its maker before maker-checker existed.
    legacy_id = uuid.uuid4()
    with tenant_session(org_id, admin_id, "admin") as db:
        db.add(
            ManualJournalDraft(
                id=legacy_id,
                org_id=org_id,
                entry_date=today_lagos(),
                description="Self-approved journal",
                lines=lines,
                status="approved",
                created_by_account_id=admin_id,
            )
        )
        instance = ApprovalInstance(
            org_id=org_id,
            request_type=ApprovalRequestType.MANUAL_JOURNAL,
            request_id=legacy_id,
            requester_account_id=admin_id,
            status=ApprovalInstanceStatus.APPROVED,
            current_step=1,
        )
        db.add(instance)
        db.flush()
        db.add(
            ApprovalInstanceDecision(
                org_id=org_id,
                approval_instance_id=instance.id,
                step_order=1,
                decision=ApprovalDecisionType.APPROVE,
                decided_by_account_id=admin_id,
                decided_by_role="admin",
            )
        )

    report = _report(admin)
    assert _found(report) == {("manual_journal_self_approved", str(legacy_id))}
    assert report["findings"][0]["reference"] == "Self-approved journal"


def _audit(org_id: uuid.UUID, account_id: uuid.UUID, entity_id: uuid.UUID, **event: object):
    with tenant_session(org_id, account_id, "admin") as db:
        db.add(
            AuditLog(
                org_id=org_id,
                account_id=account_id,
                role="admin",
                entity_type="contractor_invoice",
                entity_id=entity_id,
                event_metadata={},
                **event,
            )
        )


def test_the_range_is_on_the_second_step_in_nigeria_calendar_days() -> None:
    org_id, admin_id, admin = _seeded_admin("sod-range-admin@example.com")
    invoice = uuid.uuid4()
    _audit(
        org_id,
        admin_id,
        invoice,
        action="contractor_invoice.create",
        created_at=datetime(2026, 2, 20, 9, 0, tzinfo=UTC),
    )
    # 23:30 UTC on 1 March is already 2 March in Lagos.
    _audit(
        org_id,
        admin_id,
        invoice,
        action="contractor_invoice.pay",
        created_at=datetime(2026, 3, 1, 23, 30, tzinfo=UTC),
    )
    expected = {("contractor_invoice_entered_and_paid", str(invoice))}

    assert _found(_report(admin, from_date="2026-03-02")) == expected
    assert _found(_report(admin, from_date="2026-03-02", to_date="2026-03-02")) == expected
    assert _found(_report(admin, to_date="2026-03-01")) == set()
    # Only the second step counts: the invoice was entered in February.
    assert _found(_report(admin, from_date="2026-02-01", to_date="2026-02-28")) == set()

    backwards = client.get(
        REPORT, headers=admin, params={"from_date": "2026-03-02", "to_date": "2026-03-01"}
    )
    assert backwards.status_code == 400


def test_auditors_can_read_and_export_it_and_other_roles_cannot() -> None:
    org_id, admin_id, admin = _seeded_admin("sod-access-admin@example.com")
    invoice = uuid.uuid4()
    for action in ("contractor_invoice.create", "contractor_invoice.pay"):
        _audit(org_id, admin_id, invoice, action=action, created_at=datetime.now(UTC))

    _auditor_id, auditor = _login(org_id, Role.AUDITOR, "sod-access-auditor@example.com")
    report = _report(auditor)
    assert len(report["findings"]) == 1
    assert [check["rule"] for check in report["checks"]] == [check.rule for check in CHECKS]
    assert report["not_detectable"]

    exported = client.get(f"{REPORT}/export", headers=auditor)
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
    header = next(index for index, row in enumerate(rows) if row and row[0] == "Check")
    data = [row for row in rows[header + 1 :] if row]
    assert len(data) == 1
    assert data[0][0] == "Contractor invoice entered and paid by the same person"
    assert data[0][2] == "sod-access-admin@example.com"
    audit = client.get(
        "/api/v1/audit-log",
        headers=admin,
        params={"action": "report.segregation_of_duties.export"},
    ).json()
    assert len(audit) == 1

    create_account_with_membership(org_id, Role.MANAGER, email="sod-access-manager@example.com")
    manager = auth_headers(login("sod-access-manager@example.com")["access_token"])
    assert client.get(REPORT, headers=manager).status_code == 403
    assert client.get(f"{REPORT}/export", headers=manager).status_code == 403
