import uuid
from datetime import date

from app.core.db import tenant_session
from app.core.security import decode_token
from app.domain.accounting.posting_rules import PostingLine
from app.models import Role
from app.models.journal_entry import JournalSourceType
from app.services.posting import post_journal, today_lagos
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_and_lock_pay_run,
    create_org,
    login,
    login_with_mfa,
    post_manual_journal_for_test,
)


def _admin_headers(org_id, email: str = "gl-admin@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def _seed_org_with_accounts(email: str) -> tuple[object, dict[str, str]]:
    org_id = create_org()
    headers = _admin_headers(org_id, email=email)
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return org_id, headers


def _manual_journal_payload(description: str = "manual journal") -> dict:
    return {
        "entry_date": today_lagos().isoformat(),
        "description": description,
        "lines": [
            {"account_code": "cash", "debit_minor": 500_000},
            {"account_code": "net_pay_payable", "credit_minor": 500_000},
        ],
    }


def test_legacy_direct_journal_posting_is_disabled() -> None:
    _org_id, headers = _seed_org_with_accounts("gl-admin1@example.com")
    response = client.post(
        "/api/v1/general-ledger/journal-entries",
        headers=headers,
        json=_manual_journal_payload(),
    )
    assert response.status_code == 409
    assert "disabled" in response.json()["detail"]


def test_manual_journal_is_not_posted_until_a_different_account_approves() -> None:
    org_id, maker_headers = _seed_org_with_accounts("gl-admin2@example.com")
    submitted = client.post(
        "/api/v1/general-ledger/journal-drafts",
        headers=maker_headers,
        json=_manual_journal_payload("owner capital injection"),
    )
    assert submitted.status_code == 201, submitted.text
    draft = submitted.json()
    assert draft["status"] == "pending"
    assert draft["posted_journal_entry_id"] is None

    before = client.get("/api/v1/general-ledger/entries", headers=maker_headers)
    assert before.status_code == 200
    assert before.json() == []

    self_approval = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft['id']}/approve",
        headers=maker_headers,
        json={},
    )
    assert self_approval.status_code == 403
    assert "maker" in self_approval.json()["detail"]

    approver_headers = _admin_headers(org_id, email="gl-approver2@example.com")
    approved = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft['id']}/approve",
        headers=approver_headers,
        json={},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "posted"
    assert approved.json()["posted_journal_entry_id"]

    after = client.get("/api/v1/general-ledger/entries", headers=approver_headers)
    assert after.status_code == 200
    assert len(after.json()) == 2
    assert len({line["journal_entry_id"] for line in after.json()}) == 1


def test_rejected_manual_journal_never_posts_to_the_ledger() -> None:
    org_id, maker_headers = _seed_org_with_accounts("gl-admin3@example.com")
    submitted = client.post(
        "/api/v1/general-ledger/journal-drafts",
        headers=maker_headers,
        json=_manual_journal_payload("reject this journal"),
    )
    assert submitted.status_code == 201, submitted.text
    draft_id = submitted.json()["id"]

    approver_headers = _admin_headers(org_id, email="gl-approver3@example.com")
    rejected = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft_id}/reject",
        headers=approver_headers,
        json={"comment": "Supporting document missing"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["posted_journal_entry_id"] is None

    entries = client.get("/api/v1/general-ledger/entries", headers=approver_headers)
    assert entries.status_code == 200
    assert entries.json() == []


def test_manager_cannot_view_general_ledger() -> None:
    org_id, _headers = _seed_org_with_accounts("gl-admin4@example.com")

    manager_email = "gl-manager@example.com"
    create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_headers = auth_headers(login(manager_email)["access_token"])

    denied = client.get("/api/v1/general-ledger/entries", headers=manager_headers)
    assert denied.status_code == 403


def test_payroll_ledger_entries_carry_the_employees_department() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="gl-admin-dept@example.com")
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text

    dept = client.post("/api/v1/departments", headers=headers, json={"name": "Engineering"})
    assert dept.status_code == 201, dept.text
    department_id = dept.json()["id"]

    created = client.post(
        "/api/v1/employees",
        headers=headers,
        json={
            "employee_number": "EMP-GL-1",
            "full_name": "Dept Employee",
            "state_of_residence": "Lagos",
            "employment_type": "permanent",
            "date_of_joining": "2025-01-01",
            "basic_minor": 30000000,
            "housing_minor": 15000000,
            "transport_minor": 5000000,
            "tin": "12345678-0001",
            "department_id": department_id,
        },
    )
    assert created.status_code == 201, created.text
    employee_id = created.json()["id"]

    create_and_lock_pay_run(headers, employee_ids=[employee_id])

    all_entries = client.get(
        "/api/v1/general-ledger/entries",
        headers=headers,
        params={"account": "payroll_expense_gross"},
    )
    assert all_entries.status_code == 200, all_entries.text
    assert all_entries.json()[0]["department_id"] == department_id

    filtered = client.get(
        "/api/v1/general-ledger/entries", headers=headers, params={"department_id": department_id}
    )
    assert filtered.status_code == 200, filtered.text
    assert len(filtered.json()) > 0
    assert all(e["department_id"] == department_id for e in filtered.json())

    # A reversal's compensating entries carry over the same allocation.
    pay_run_id = all_entries.json()[0]["pay_run_id"]
    reversal = client.post(f"/api/v1/pay-runs/{pay_run_id}/reverse", headers=headers)
    assert reversal.status_code == 200, reversal.text
    after_reversal = client.get(
        "/api/v1/general-ledger/entries", headers=headers, params={"department_id": department_id}
    )
    assert after_reversal.status_code == 200, after_reversal.text
    assert len(after_reversal.json()) > len(filtered.json())


def test_manual_journal_posts_only_after_every_configured_approval_step() -> None:
    org_id, maker_headers = _seed_org_with_accounts("gl-maker-chain@example.com")
    configured = client.put(
        "/api/v1/approval-workflow-steps/manual_journal",
        headers=maker_headers,
        json=[
            {"eligibility_type": "role", "eligible_role": "payroll_manager"},
            {"eligibility_type": "role", "eligible_role": "accountant"},
        ],
    )
    assert configured.status_code == 200, configured.text

    submitted = client.post(
        "/api/v1/general-ledger/journal-drafts",
        headers=maker_headers,
        json=_manual_journal_payload("two-step journal"),
    )
    assert submitted.status_code == 201, submitted.text
    draft_id = submitted.json()["id"]

    payroll_manager_id = create_account_with_membership(
        org_id, Role.PAYROLL_MANAGER, email="gl-maker-chain-payroll@example.com"
    )
    payroll_manager_headers = auth_headers(
        login_with_mfa(
            payroll_manager_id, "gl-maker-chain-payroll@example.com", Role.PAYROLL_MANAGER
        )["access_token"]
    )
    first = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft_id}/approve",
        headers=payroll_manager_headers,
        json={},
    )
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "pending"
    assert first.json()["posted_journal_entry_id"] is None
    assert client.get("/api/v1/general-ledger/entries", headers=maker_headers).json() == []

    accountant_id = create_account_with_membership(
        org_id, Role.ACCOUNTANT, email="gl-maker-chain-accountant@example.com"
    )
    accountant_headers = auth_headers(
        login_with_mfa(accountant_id, "gl-maker-chain-accountant@example.com", Role.ACCOUNTANT)[
            "access_token"
        ]
    )
    final = client.post(
        f"/api/v1/general-ledger/journal-drafts/{draft_id}/approve",
        headers=accountant_headers,
        json={},
    )
    assert final.status_code == 200, final.text
    assert final.json()["status"] == "posted"
    assert len(client.get("/api/v1/general-ledger/entries", headers=maker_headers).json()) == 2


def test_account_ledger_returns_brought_forward_and_running_balances() -> None:
    _org_id, headers = _seed_org_with_accounts("gl-account-ledger@example.com")
    post_manual_journal_for_test(
        headers,
        description="Opening cash movement",
        lines=[
            {"account_code": "cash", "debit_minor": 125_000},
            {"account_code": "net_pay_payable", "credit_minor": 125_000},
        ],
    )
    first = client.get(
        "/api/v1/general-ledger/accounts/cash/ledger",
        headers=headers,
        params={"from_date": today_lagos().isoformat()},
    )
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["account"] == "cash"
    assert payload["account_name"] == "Cash and Bank"
    assert payload["entries"]
    assert payload["entries"][-1]["running_balance_minor"] == 125_000
    assert payload["closing_balance_minor"] == 125_000
    assert payload["truncated"] is False

    invalid = client.get(
        "/api/v1/general-ledger/accounts/cash/ledger",
        headers=headers,
        params={"from_date": "2026-12-31", "to_date": "2026-01-01"},
    )
    assert invalid.status_code == 400


def _post_dated(headers: dict[str, str], entry_date: date, amount: int) -> None:
    """Cash received as revenue, dated `entry_date`, posted now."""
    claims = decode_token(headers["Authorization"].removeprefix("Bearer "), expected_type="access")
    with tenant_session(claims.org_id, claims.account_id, claims.role) as db:
        post_journal(
            db,
            org_id=claims.org_id,
            entry_date=entry_date,
            source_type=JournalSourceType.MANUAL_JOURNAL,
            source_id=uuid.uuid4(),
            source_event="test.manual_journal",
            description="Cash sale",
            lines=[
                PostingLine(account="cash", debit_minor=amount),
                PostingLine(account="revenue", credit_minor=amount),
            ],
            actor_account_id=claims.account_id,
        )


def test_trial_balance_as_of_a_date_counts_only_journals_dated_by_then() -> None:
    _, headers = _seed_org_with_accounts("gl-tb-as-of@example.com")
    _post_dated(headers, date(2026, 1, 15), 100_000_00)
    _post_dated(headers, today_lagos(), 50_000_00)

    def cash(params: dict[str, str]) -> int:
        response = client.get(
            "/api/v1/general-ledger/trial-balance", headers=headers, params=params
        )
        assert response.status_code == 200, response.text
        return {line["account"]: line["total_debit_minor"] for line in response.json()}["cash"]

    assert cash({"as_of": "2026-01-31"}) == 100_000_00
    assert cash({}) == 150_000_00


def test_trial_balance_report_groups_by_type_and_checks_the_totals() -> None:
    _, headers = _seed_org_with_accounts("gl-tb-report@example.com")
    _post_dated(headers, date(2026, 1, 15), 100_000_00)
    _post_dated(headers, today_lagos(), 50_000_00)

    response = client.get(
        "/api/v1/general-ledger/trial-balance/report",
        headers=headers,
        params={"as_of": "2026-01-31"},
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["as_of"] == "2026-01-31"
    assert [
        (g["account_type"], [line["account"] for line in g["lines"]], g["total_debit_minor"])
        for g in report["groups"]
    ] == [("asset", ["cash"], 100_000_00), ("revenue", ["revenue"], 0)]
    assert report["groups"][1]["total_credit_minor"] == 100_000_00
    assert report["total_debit_minor"] == report["total_credit_minor"] == 100_000_00
    assert report["difference_minor"] == 0
    assert report["balanced"] is True

    everything = client.get("/api/v1/general-ledger/trial-balance/report", headers=headers).json()
    assert everything["as_of"] is None
    assert everything["total_debit_minor"] == 150_000_00
