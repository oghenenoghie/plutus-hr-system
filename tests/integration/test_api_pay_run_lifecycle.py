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

# basic + housing + transport from api_helpers.create_employee's defaults —
# what pensionable_pay_minor should equal regardless of a bonus on top.
_DEFAULT_PENSIONABLE_PAY_MINOR = 300_000_00 + 150_000_00 + 50_000_00


def _admin_headers(org_id, email: str = "lifecycle-admin@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.PAYROLL_MANAGER, email=email)
    tokens = login_with_mfa(account_id, email, Role.PAYROLL_MANAGER)
    return auth_headers(tokens["access_token"])


def _auditor_headers(org_id, email: str = "lifecycle-auditor@example.com") -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.AUDITOR, email=email)
    tokens = login_with_mfa(account_id, email, Role.AUDITOR)
    return auth_headers(tokens["access_token"])


def _create_draft(headers: dict[str, str], **overrides) -> dict:
    body = {
        "period_start": "2026-01-01",
        "period_end": "2026-01-31",
        "frequency": "monthly",
        **overrides,
    }
    if "employee_ids" in body:
        body["employee_ids"] = [str(employee_id) for employee_id in body["employee_ids"]]
    response = client.post("/api/v1/pay-runs", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_full_lifecycle_draft_validate_lock_mark_paid() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id)
    create_employee(org_id, employee_number="EMP-LC-1")

    draft = _create_draft(headers)
    assert draft["status"] == "draft"
    assert draft["locked_at"] is None

    validated = client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    assert validated.status_code == 200, validated.text
    assert validated.json()["status"] == "validated"

    locked = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text
    body = locked.json()
    assert body["status"] == "locked"
    assert body["locked_at"] is not None
    assert body["employee_count"] == 1

    not_paid_twice = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert not_paid_twice.status_code == 409

    paid = client.post(f"/api/v1/pay-runs/{draft['id']}/mark-paid", headers=headers)
    assert paid.status_code == 200, paid.text
    assert paid.json()["disbursed_at"] is not None


def test_discard_draft_and_validated_runs_but_not_locked() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin2@example.com")
    create_employee(org_id, employee_number="EMP-LC-2")

    draft = _create_draft(headers)
    discarded = client.post(f"/api/v1/pay-runs/{draft['id']}/discard", headers=headers)
    assert discarded.status_code == 204
    assert client.get(f"/api/v1/pay-runs/{draft['id']}", headers=headers).status_code == 404

    draft2 = _create_draft(headers, period_start="2026-02-01", period_end="2026-02-28")
    client.post(f"/api/v1/pay-runs/{draft2['id']}/validate", headers=headers, json={})
    discarded2 = client.post(f"/api/v1/pay-runs/{draft2['id']}/discard", headers=headers)
    assert discarded2.status_code == 204

    draft3 = _create_draft(headers, period_start="2026-03-01", period_end="2026-03-31")
    client.post(f"/api/v1/pay-runs/{draft3['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft3['id']}/lock", headers=headers)
    not_discardable = client.post(f"/api/v1/pay-runs/{draft3['id']}/discard", headers=headers)
    assert not_discardable.status_code == 409


def test_reverse_locked_run_restores_loan_and_posts_correcting_ledger_entries() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin3@example.com")
    employee_email = "loanee@example.com"
    employee_account_id = create_account_with_membership(
        org_id, Role.EMPLOYEE, email=employee_email
    )
    employee_id = create_employee(
        org_id, account_id=employee_account_id, employee_number="EMP-LC-3"
    )

    employee_headers = auth_headers(login(employee_email)["access_token"])
    loan = client.post(
        "/api/v1/loans/me",
        headers=employee_headers,
        json={"principal_minor": 50_000_00, "num_installments": 1, "start_date": "2026-01-01"},
    )
    assert loan.status_code == 201, loan.text
    loan_id = loan.json()["id"]

    approval = client.post(f"/api/v1/loans/{loan_id}/approve", headers=headers)
    assert approval.status_code == 200, approval.text
    assert approval.json()["status"] == "active"

    draft = _create_draft(headers, employee_ids=[employee_id])
    client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    locked = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text

    paid_off = client.get(f"/api/v1/loans/{loan_id}", headers=headers)
    assert paid_off.json()["status"] == "paid_off"
    assert paid_off.json()["outstanding_minor"] == 0

    entries_before = client.get(
        "/api/v1/general-ledger/entries", headers=headers, params={"pay_run_id": draft["id"]}
    ).json()
    assert entries_before, "expected the locked run's own postings"

    reversed_run = client.post(f"/api/v1/pay-runs/{draft['id']}/reverse", headers=headers)
    assert reversed_run.status_code == 200, reversed_run.text
    assert reversed_run.json()["status"] == "reversed"
    assert reversed_run.json()["reversed_at"] is not None

    restored = client.get(f"/api/v1/loans/{loan_id}", headers=headers)
    assert restored.json()["status"] == "active"
    assert restored.json()["outstanding_minor"] == 50_000_00

    entries_after = client.get(
        "/api/v1/general-ledger/entries", headers=headers, params={"pay_run_id": draft["id"]}
    ).json()
    # The original postings plus one mirrored reversal for each.
    assert len(entries_after) == 2 * len(entries_before)
    assert sum(e["debit_minor"] for e in entries_after) == sum(
        e["credit_minor"] for e in entries_after
    )

    cannot_reverse_twice = client.post(f"/api/v1/pay-runs/{draft['id']}/reverse", headers=headers)
    assert cannot_reverse_twice.status_code == 409


def test_reversed_run_no_longer_counts_toward_cumulative_paye() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin4@example.com")
    # High pay so PAYE is nonzero and a second period's cumulative
    # calculation would visibly differ if run1 were still being counted.
    employee_id = create_employee(
        org_id,
        employee_number="EMP-LC-4",
        basic_minor=900_000_00,
        housing_minor=450_000_00,
        transport_minor=150_000_00,
    )

    draft1 = _create_draft(headers, employee_ids=[employee_id])
    client.post(f"/api/v1/pay-runs/{draft1['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft1['id']}/lock", headers=headers)
    run1_payslip = client.get(f"/api/v1/pay-runs/{draft1['id']}/payslips", headers=headers).json()[
        0
    ]

    reverse_response = client.post(f"/api/v1/pay-runs/{draft1['id']}/reverse", headers=headers)
    assert reverse_response.status_code == 200, reverse_response.text

    draft2 = _create_draft(
        headers, period_start="2026-02-01", period_end="2026-02-28", employee_ids=[employee_id]
    )
    client.post(f"/api/v1/pay-runs/{draft2['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft2['id']}/lock", headers=headers)
    run2_payslip = client.get(f"/api/v1/pay-runs/{draft2['id']}/payslips", headers=headers).json()[
        0
    ]

    # If run1 still counted, run2's cumulative chargeable income would be
    # roughly double a lone first period's instead of matching it exactly.
    assert (
        run2_payslip["cumulative_chargeable_income_minor"]
        == (run1_payslip["cumulative_chargeable_income_minor"])
    )
    assert run2_payslip["paye_minor"] == run1_payslip["paye_minor"]


def test_gross_swing_blocks_validate_until_acknowledged() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin5@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-LC-5")

    draft1 = _create_draft(headers, employee_ids=[employee_id])
    client.post(f"/api/v1/pay-runs/{draft1['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft1['id']}/lock", headers=headers)

    give_raise = client.patch(
        f"/api/v1/employees/{employee_id}", headers=headers, json={"basic_minor": 900_000_00}
    )
    assert give_raise.status_code == 200, give_raise.text

    draft2 = _create_draft(
        headers, period_start="2026-02-01", period_end="2026-02-28", employee_ids=[employee_id]
    )
    blocked = client.post(f"/api/v1/pay-runs/{draft2['id']}/validate", headers=headers, json={})
    assert blocked.status_code == 409, blocked.text

    flags = client.get(f"/api/v1/pay-runs/{draft2['id']}/variance-flags", headers=headers).json()
    assert len(flags) == 1
    assert flags[0]["flag_type"] == "gross_swing"
    assert flags[0]["acknowledged"] is False

    overridden = client.post(
        f"/api/v1/pay-runs/{draft2['id']}/validate",
        headers=headers,
        json={"override_variance": True},
    )
    assert overridden.status_code == 200, overridden.text

    flags_after = client.get(
        f"/api/v1/pay-runs/{draft2['id']}/variance-flags", headers=headers
    ).json()
    assert flags_after[0]["acknowledged"] is True

    locked = client.post(f"/api/v1/pay-runs/{draft2['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text


def test_employee_missing_from_run_is_flagged() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin6@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-LC-6A")
    other_employee_id = create_employee(org_id, employee_number="EMP-LC-6B")

    draft1 = _create_draft(headers, employee_ids=[employee_id, other_employee_id])
    client.post(f"/api/v1/pay-runs/{draft1['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft1['id']}/lock", headers=headers)

    draft2 = _create_draft(
        headers,
        period_start="2026-02-01",
        period_end="2026-02-28",
        employee_ids=[employee_id],
    )
    blocked = client.post(f"/api/v1/pay-runs/{draft2['id']}/validate", headers=headers, json={})
    assert blocked.status_code == 409

    flags = client.get(f"/api/v1/pay-runs/{draft2['id']}/variance-flags", headers=headers).json()
    assert len(flags) == 1
    assert flags[0]["flag_type"] == "employee_missing"
    assert flags[0]["employee_id"] == str(other_employee_id)


def test_bonus_run_adds_taxable_non_pensionable_extra_earnings() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin7@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-LC-7A")
    other_employee_id = create_employee(org_id, employee_number="EMP-LC-7B")

    draft = _create_draft(
        headers,
        employee_ids=[employee_id, other_employee_id],
        run_type="bonus",
        extra_earnings_by_employee={str(employee_id): 500_000_00},
    )
    assert draft["run_type"] == "bonus"

    client.post(
        f"/api/v1/pay-runs/{draft['id']}/validate",
        headers=headers,
        json={"override_variance": True},
    )
    client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)

    payslips = {
        payslip["employee_id"]: payslip
        for payslip in client.get(
            f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers
        ).json()
    }

    bonused = payslips[str(employee_id)]
    assert bonused["derivation"]["inputs"]["extra_other_earnings_minor"] == 500_000_00
    assert bonused["pensionable_pay_minor"] == _DEFAULT_PENSIONABLE_PAY_MINOR
    assert bonused["gross_minor"] > payslips[str(other_employee_id)]["gross_minor"]

    unbonused = payslips[str(other_employee_id)]
    assert unbonused["derivation"]["inputs"]["extra_other_earnings_minor"] == 0


def test_extra_earnings_for_employee_outside_run_is_rejected() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin8@example.com")
    in_run = create_employee(org_id, employee_number="EMP-LC-8A")
    outside_run = create_employee(org_id, employee_number="EMP-LC-8B")

    response = client.post(
        "/api/v1/pay-runs",
        headers=headers,
        json={
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
            "frequency": "monthly",
            "employee_ids": [str(in_run)],
            "extra_earnings_by_employee": {str(outside_run): 100_000_00},
        },
    )
    assert response.status_code == 400


def test_loan_deduction_yields_entirely_when_it_would_exceed_net_pay() -> None:
    """Deduction priority is statutory -> loans -> benefits -> union dues:
    a loan installment that would overdraw net pay after statutory
    deductions is skipped whole for this period (never partially
    deducted, never blows up the run) and simply waits for the next one.
    """
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-admin9@example.com")
    employee_email = "big-loan@example.com"
    employee_account_id = create_account_with_membership(
        org_id, Role.EMPLOYEE, email=employee_email
    )
    employee_id = create_employee(
        org_id, account_id=employee_account_id, employee_number="EMP-LC-9"
    )

    employee_headers = auth_headers(login(employee_email)["access_token"])
    # At the eligibility cap (3x monthly pay) in a single installment, this
    # is guaranteed to exceed one period's net pay, which is always well
    # under 3x one period's *gross* pay once statutory deductions apply.
    loan = client.post(
        "/api/v1/loans/me",
        headers=employee_headers,
        json={
            "principal_minor": 3 * _DEFAULT_PENSIONABLE_PAY_MINOR,
            "num_installments": 1,
            "start_date": "2026-01-01",
        },
    )
    assert loan.status_code == 201, loan.text
    loan_id = loan.json()["id"]

    approval = client.post(f"/api/v1/loans/{loan_id}/approve", headers=headers)
    assert approval.status_code == 200, approval.text
    assert approval.json()["status"] == "active"

    draft = _create_draft(headers, employee_ids=[employee_id])
    client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)

    payslip = client.get(f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers).json()[0]
    assert payslip["derivation"]["inputs"]["loan_id"] == loan_id
    assert payslip["net_minor"] > 0

    still_owed = client.get(f"/api/v1/loans/{loan_id}", headers=headers).json()
    assert still_owed["status"] == "active"
    assert still_owed["outstanding_minor"] == 3 * _DEFAULT_PENSIONABLE_PAY_MINOR


def _trial_balance(headers: dict[str, str]) -> dict[str, int]:
    response = client.get("/api/v1/general-ledger/trial-balance", headers=headers)
    assert response.status_code == 200, response.text
    return {line["account"]: line["balance_minor"] for line in response.json()}


def test_auditor_can_read_pay_run_preview_but_cannot_mutate() -> None:
    org_id = create_org()
    manager_headers = _admin_headers(org_id, email="lifecycle-auditor-manager@example.com")
    create_employee(org_id, employee_number="EMP-AUDIT-PREVIEW")
    draft = _create_draft(manager_headers)

    auditor_headers = _auditor_headers(org_id)
    preview = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=auditor_headers)
    assert preview.status_code == 200, preview.text
    assert len(preview.json()) == 1

    charges = client.get(
        f"/api/v1/pay-runs/{draft['id']}/statutory-charges", headers=auditor_headers
    )
    assert charges.status_code == 200, charges.text

    validate = client.post(
        f"/api/v1/pay-runs/{draft['id']}/validate", headers=auditor_headers, json={}
    )
    assert validate.status_code == 403


def test_preview_shows_each_payslip_without_posting_anything() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-preview@example.com")
    create_employee(org_id, employee_number="EMP-PV-1")
    create_employee(org_id, employee_number="EMP-PV-2", basic_minor=200_000_00)
    draft = _create_draft(headers)

    preview = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    slips = preview.json()
    assert [slip["gross_minor"] for slip in slips] == [
        _DEFAULT_PENSIONABLE_PAY_MINOR,
        _DEFAULT_PENSIONABLE_PAY_MINOR - 100_000_00,
    ]
    # Nothing was written: no payslips, no ledger lines, the run still a draft.
    assert client.get(f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers).json() == []
    assert not any(_trial_balance(headers).values())
    assert client.get(f"/api/v1/pay-runs/{draft['id']}", headers=headers).json()["status"] == (
        "draft"
    )

    # Previewing again, and after validating, gives the same figures...
    figures = ("gross_minor", "pension_employee_minor", "nhf_minor", "paye_minor", "net_minor")

    def amounts(payslips: list[dict]) -> list[list[int]]:
        return sorted([slip[key] for key in figures] for slip in payslips)

    repeat = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=headers).json()
    assert amounts(repeat) == amounts(slips)
    validated = client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    assert validated.status_code == 200, validated.text
    again = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=headers).json()
    assert amounts(again) == amounts(slips)

    # ...that locking then posts, exactly.
    locked = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text
    posted = client.get(f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers).json()
    assert amounts(posted) == amounts(slips)
    assert _trial_balance(headers)["payroll_expense_gross"] == sum(s["gross_minor"] for s in slips)

    after_lock = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=headers)
    assert after_lock.status_code == 409


def test_preview_shows_an_employee_without_a_tin_but_validation_refuses_them() -> None:
    """The figures don't depend on the TIN, so a draft run shows them; the
    TIN is still a hard gate, named by readiness and enforced at validation."""
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-preview-tin@example.com")
    no_tin = create_employee(org_id, employee_number="EMP-NO-TIN", tin="")
    create_employee(org_id, employee_number="EMP-WITH-TIN", email="with-tin@example.com")
    draft = _create_draft(headers)

    preview = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    slips = {slip["employee_id"]: slip for slip in preview.json()}
    assert slips[str(no_tin)]["gross_minor"] == _DEFAULT_PENSIONABLE_PAY_MINOR
    assert slips[str(no_tin)]["net_minor"] > 0

    readiness = client.get(f"/api/v1/pay-runs/{draft['id']}/readiness", headers=headers)
    assert readiness.status_code == 200, readiness.text
    issues = {(issue["employee_number"], issue["code"]): issue for issue in readiness.json()}
    assert issues[("EMP-NO-TIN", "missing_tin")]["severity"] == "blocker"
    assert issues[("EMP-NO-TIN", "missing_email")]["severity"] == "warning"
    assert issues[("EMP-NO-TIN", "missing_bank_account")]["severity"] == "warning"
    assert ("EMP-WITH-TIN", "missing_tin") not in issues
    assert ("EMP-WITH-TIN", "missing_email") not in issues

    validated = client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    assert validated.status_code == 409
    assert "EMP-NO-TIN" in validated.json()["detail"]
    assert "no valid TIN" in validated.json()["detail"]

    # Adding the TIN is all it takes.
    patched = client.patch(
        f"/api/v1/employees/{no_tin}", headers=headers, json={"tin": "87654321-0001"}
    )
    assert patched.status_code == 200, patched.text
    validated = client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    assert validated.status_code == 200, validated.text


def test_payslip_records_how_its_paye_was_reached() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-paye-working@example.com")
    # Pensionable 1,600,000; less pension 8% (128,000) and NHF 2.5% of basic
    # (25,000): chargeable 1,447,000. The first 800,000 is taxed at 0% and
    # the next 647,000 at 15% (nigeria-statutory-compliance.md §1).
    create_employee(
        org_id,
        employee_number="EMP-PAYE-1",
        basic_minor=1_000_000_00,
        housing_minor=500_000_00,
        transport_minor=100_000_00,
    )
    draft = _create_draft(headers)
    (slip,) = client.get(f"/api/v1/pay-runs/{draft['id']}/preview", headers=headers).json()
    working = slip["derivation"]["paye_working"]
    assert working["chargeable_income_to_date_minor"] == 1_447_000_00
    assert [(band["taxed_minor"], band["tax_minor"]) for band in working["bands"]] == [
        (800_000_00, 0),
        (647_000_00, 97_050_00),
    ]
    assert working["tax_due_to_date_minor"] == 97_050_00
    assert working["withheld_before_minor"] == 0
    assert working["this_period_minor"] == slip["paye_minor"] == 97_050_00
    assert working["first_band_ceiling_minor"] == 800_000_00


def test_statutory_charges_preview_matches_what_posting_records() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-charges@example.com")
    create_employee(org_id, employee_number="EMP-CH-1")
    create_employee(org_id, employee_number="EMP-CH-2")
    draft = _create_draft(headers)

    preview = client.get(f"/api/v1/pay-runs/{draft['id']}/statutory-charges", headers=headers)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["basis"] == "preview"
    by_scheme = {charge["scheme"]: charge for charge in body["charges"]}
    base = 2 * _DEFAULT_PENSIONABLE_PAY_MINOR
    assert by_scheme["pension"]["employee_minor"] == base * 8 // 100
    assert by_scheme["pension"]["employer_minor"] == base * 10 // 100
    assert by_scheme["nhf"]["employee_minor"] == 2 * 300_000_00 * 25 // 1000
    assert by_scheme["nsitf"]["employer_minor"] == base // 100
    assert by_scheme["nsitf"]["employee_minor"] == 0
    assert by_scheme["paye"]["state"] == "Lagos"
    assert body["employer_costs_minor"] == base * 10 // 100 + base // 100

    client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    locked = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text
    posted = client.get(f"/api/v1/pay-runs/{draft['id']}/statutory-charges", headers=headers).json()
    assert posted["basis"] == "posted"

    def nonzero(charges: list[dict]) -> dict[str, tuple[int, int, str | None]]:
        return {
            c["scheme"]: (c["employee_minor"], c["employer_minor"], c["due_date"])
            for c in charges
            if c["total_minor"]
        }

    assert nonzero(posted["charges"]) == nonzero(body["charges"])
    assert posted["employee_deductions_minor"] == body["employee_deductions_minor"]
    assert posted["employer_costs_minor"] == body["employer_costs_minor"]


def test_employee_pension_rates_above_the_minimum_are_used_and_below_it_refused() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-pension@example.com")
    employee = {
        "employee_number": "EMP-PEN-1",
        "full_name": "Richer Scheme",
        "state_of_residence": "Lagos",
        "employment_type": "permanent",
        "date_of_joining": "2025-01-01",
        "basic_minor": 300_000_00,
        "housing_minor": 150_000_00,
        "transport_minor": 50_000_00,
        "tin": "12345678-0001",
    }
    too_low = client.post(
        "/api/v1/employees",
        headers=headers,
        json={**employee, "pension_employee_rate_ppm": 70_000},
    )
    assert too_low.status_code == 400
    assert "statutory minimum (8%)" in too_low.json()["detail"]

    created = client.post(
        "/api/v1/employees",
        headers=headers,
        json={
            **employee,
            "pension_employee_rate_ppm": 100_000,
            "pension_employer_rate_ppm": 150_000,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["pension_employee_rate_ppm"] == 100_000

    draft = _create_draft(headers)
    client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    [slip] = client.get(f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers).json()
    assert slip["pension_employee_minor"] == _DEFAULT_PENSIONABLE_PAY_MINOR * 10 // 100
    assert slip["pension_employer_minor"] == _DEFAULT_PENSIONABLE_PAY_MINOR * 15 // 100

    lowered = client.patch(
        f"/api/v1/employees/{created.json()['id']}",
        headers=headers,
        json={"pension_employer_rate_ppm": 90_000},
    )
    assert lowered.status_code == 400
    assert "statutory minimum (10%)" in lowered.json()["detail"]


def test_pay_run_disbursement_status_tracks_failed_attempt_and_retry() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-disbursement-status@example.com")
    create_employee(org_id, employee_number="EMP-DISBURSEMENT-1")
    draft = _create_draft(headers)
    validated = client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    assert validated.status_code == 200, validated.text
    locked = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text
    [payslip] = client.get(f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers).json()

    status_url = f"/api/v1/pay-runs/{draft['id']}/disbursement-status"
    pending = client.get(status_url, headers=headers)
    assert pending.status_code == 200, pending.text
    [row] = pending.json()
    assert row["payslip_id"] == payslip["id"]
    assert row["status"] is None
    assert row["attempt_count"] == 0
    assert row["net_minor"] == payslip["net_minor"]

    outcome_url = f"/api/v1/pay-runs/{draft['id']}/payslips/{payslip['id']}/disbursement-outcome"
    failed = client.post(
        outcome_url,
        headers=headers,
        json={
            "status": "failed",
            "reference": "BANK-REJECT-1",
            "note": "Invalid account",
        },
    )
    assert failed.status_code == 201, failed.text

    [failed_row] = client.get(status_url, headers=headers).json()
    assert failed_row["status"] == "failed"
    assert failed_row["attempt_count"] == 1
    assert failed_row["latest_reference"] == "BANK-REJECT-1"
    assert failed_row["latest_note"] == "Invalid account"

    settled = client.post(
        outcome_url,
        headers=headers,
        json={"status": "settled", "reference": "BANK-SETTLED-2"},
    )
    assert settled.status_code == 201, settled.text
    [settled_row] = client.get(status_url, headers=headers).json()
    assert settled_row["status"] == "settled"
    assert settled_row["attempt_count"] == 2
    assert settled_row["latest_reference"] == "BANK-SETTLED-2"



def test_pay_run_disbursement_reconciliation_summarises_settled_and_failed_payments() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, email="lifecycle-disbursement-reconciliation@example.com")
    create_employee(org_id, employee_number="EMP-RECON-1")
    create_employee(org_id, employee_number="EMP-RECON-2", basic_minor=200_000_00)
    draft = _create_draft(headers)
    validated = client.post(f"/api/v1/pay-runs/{draft['id']}/validate", headers=headers, json={})
    assert validated.status_code == 200, validated.text
    locked = client.post(f"/api/v1/pay-runs/{draft['id']}/lock", headers=headers)
    assert locked.status_code == 200, locked.text
    payslips = client.get(f"/api/v1/pay-runs/{draft['id']}/payslips", headers=headers).json()
    assert len(payslips) == 2

    for payslip, outcome in zip(payslips, ("settled", "failed"), strict=True):
        response = client.post(
            f"/api/v1/pay-runs/{draft['id']}/payslips/{payslip['id']}/disbursement-outcome",
            headers=headers,
            json={"status": outcome, "reference": f"RECON-{outcome.upper()}"},
        )
        assert response.status_code == 201, response.text

    response = client.get(
        f"/api/v1/pay-runs/{draft['id']}/disbursement-reconciliation", headers=headers
    )
    assert response.status_code == 200, response.text
    result = response.json()
    settled_net = payslips[0]["net_minor"]
    failed_net = payslips[1]["net_minor"]
    assert result["employee_count"] == 2
    assert result["expected_total_minor"] == settled_net + failed_net
    assert result["settled_total_minor"] == settled_net
    assert result["failed_total_minor"] == failed_net
    assert result["pending_total_minor"] == 0
    assert result["outstanding_total_minor"] == failed_net
    assert result["settled_count"] == 1
    assert result["failed_count"] == 1
    assert result["pending_count"] == 0
    assert result["reconciliation_status"] == "exceptions"
    assert [row["status"] for row in result["exceptions"]] == ["failed"]
