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


def test_admin_can_create_an_employee() -> None:
    org_id = create_org()
    admin_email = "employees-admin1@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)

    response = client.post(
        "/api/v1/employees",
        headers=auth_headers(tokens["access_token"]),
        json={
            "employee_number": "EMP-100",
            "full_name": "Ada Okafor",
            "state_of_residence": "Lagos",
            "employment_type": "permanent",
            "date_of_joining": "2025-01-01",
            "basic_minor": 30000000,
            "housing_minor": 15000000,
            "transport_minor": 5000000,
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["employee_number"] == "EMP-100"


def test_employee_role_cannot_create_an_employee() -> None:
    org_id = create_org()
    employee_account_email = "worker@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=employee_account_email)
    create_employee(org_id, account_id=account_id)
    tokens = login(employee_account_email)

    response = client.post(
        "/api/v1/employees",
        headers=auth_headers(tokens["access_token"]),
        json={
            "employee_number": "EMP-999",
            "full_name": "Someone Else",
            "state_of_residence": "Lagos",
            "employment_type": "permanent",
            "date_of_joining": "2025-01-01",
            "basic_minor": 1,
            "housing_minor": 1,
            "transport_minor": 1,
        },
    )
    assert response.status_code == 403


def test_employee_sees_own_record_via_me_but_not_via_list() -> None:
    org_id = create_org()
    email = "self-service@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    employee_id = create_employee(org_id, account_id=account_id, employee_number="EMP-200")
    tokens = login(email)
    headers = auth_headers(tokens["access_token"])

    me = client.get("/api/v1/employees/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["id"] == str(employee_id)

    listing = client.get("/api/v1/employees", headers=headers)
    assert listing.status_code == 403


def test_employee_with_no_linked_record_gets_403_on_me() -> None:
    org_id = create_org()
    email = "no-link@example.com"
    create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    tokens = login(email)

    response = client.get("/api/v1/employees/me", headers=auth_headers(tokens["access_token"]))
    assert response.status_code == 403


def test_manager_sees_only_direct_reports() -> None:
    org_id = create_org()
    manager_email = "manager@example.com"
    manager_account_id = create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_id = create_employee(org_id, account_id=manager_account_id, employee_number="MGR-001")
    report_id = create_employee(org_id, employee_number="EMP-300", manager_id=manager_id)
    create_employee(org_id, employee_number="EMP-301")  # not a report

    tokens = login(manager_email)
    response = client.get("/api/v1/employees", headers=auth_headers(tokens["access_token"]))
    assert response.status_code == 200
    ids = {e["id"] for e in response.json()}
    assert ids == {str(report_id)}


def test_admin_can_link_account_and_update_employee() -> None:
    org_id = create_org()
    admin_email = "employees-admin@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(admin_account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])

    employee_id = create_employee(org_id, employee_number="EMP-400")
    worker_account_id = create_account_with_membership(
        org_id, Role.EMPLOYEE, email="worker2@example.com"
    )

    link = client.post(
        f"/api/v1/employees/{employee_id}/link-account",
        headers=headers,
        json={"account_id": str(worker_account_id)},
    )
    assert link.status_code == 200
    assert link.json()["account_id"] == str(worker_account_id)

    update = client.patch(
        f"/api/v1/employees/{employee_id}", headers=headers, json={"basic_minor": 500_000_00}
    )
    assert update.status_code == 200
    assert update.json()["basic_minor"] == 500_000_00


def test_admin_can_create_a_staff_login_for_an_employee_with_no_account() -> None:
    org_id = create_org()
    admin_email = "login-admin1@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(admin_account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])

    employee_id = create_employee(org_id, employee_number="EMP-410")

    response = client.post(
        f"/api/v1/employees/{employee_id}/create-login",
        headers=headers,
        json={"email": "new-staff@example.com", "password": "s3cret-pass"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email"] == "new-staff@example.com"
    assert body["role"] == "employee"
    assert body["account_id"] is not None

    staff_tokens = login("new-staff@example.com")
    assert staff_tokens["access_token"]

    detail = client.get(f"/api/v1/employees/{employee_id}", headers=headers)
    assert detail.json()["account_id"] == body["account_id"]


def test_create_login_rejects_an_employee_that_already_has_one() -> None:
    org_id = create_org()
    admin_email = "login-admin2@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(admin_account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])

    existing_account_id = create_account_with_membership(
        org_id, Role.EMPLOYEE, email="already-has-login@example.com"
    )
    employee_id = create_employee(org_id, employee_number="EMP-411", account_id=existing_account_id)

    response = client.post(
        f"/api/v1/employees/{employee_id}/create-login",
        headers=headers,
        json={"email": "second-attempt@example.com", "password": "s3cret-pass"},
    )
    assert response.status_code == 409, response.text


def test_create_login_rejects_a_duplicate_email() -> None:
    org_id = create_org()
    admin_email = "login-admin3@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(admin_account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    create_account_with_membership(org_id, Role.EMPLOYEE, email="taken@example.com")

    employee_id = create_employee(org_id, employee_number="EMP-412")

    response = client.post(
        f"/api/v1/employees/{employee_id}/create-login",
        headers=headers,
        json={"email": "taken@example.com", "password": "s3cret-pass"},
    )
    assert response.status_code == 409, response.text


def test_payroll_manager_cannot_create_a_staff_login() -> None:
    org_id = create_org()
    pm_email = "login-pm@example.com"
    pm_account_id = create_account_with_membership(org_id, Role.PAYROLL_MANAGER, email=pm_email)
    tokens = login_with_mfa(pm_account_id, pm_email, Role.PAYROLL_MANAGER)
    headers = auth_headers(tokens["access_token"])

    employee_id = create_employee(org_id, employee_number="EMP-413")

    response = client.post(
        f"/api/v1/employees/{employee_id}/create-login",
        headers=headers,
        json={"email": "blocked@example.com", "password": "s3cret-pass"},
    )
    assert response.status_code == 403, response.text


def test_employee_is_active_stage_well_past_onboarding_window() -> None:
    org_id = create_org()
    employee_id = create_employee(org_id, employee_number="EMP-500")
    admin_email = "employees-admin3@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)

    response = client.get(
        f"/api/v1/employees/{employee_id}", headers=auth_headers(tokens["access_token"])
    )
    assert response.status_code == 200
    assert response.json()["lifecycle_state"] == "active"
    assert response.json()["lifecycle_stage"] == "active"


def test_compensation_change_recorded_in_history_but_unrelated_fields_are_not() -> None:
    org_id = create_org()
    admin_email = "employees-admin4@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])

    employee_id = create_employee(org_id, employee_number="EMP-501")

    update = client.patch(
        f"/api/v1/employees/{employee_id}",
        headers=headers,
        json={"basic_minor": 400_000_00, "job_title": "Senior Engineer"},
    )
    assert update.status_code == 200

    history = client.get(f"/api/v1/employees/{employee_id}/history", headers=headers)
    assert history.status_code == 200
    events = history.json()
    assert len(events) == 1
    assert events[0]["event_type"] == "compensation_change"
    assert events[0]["detail"]["to"] == {"basic_minor": 400_000_00}
    assert events[0]["detail"]["from"] == {"basic_minor": 300_000_00}

    # A no-op update to the same value doesn't record another event.
    unchanged = client.patch(
        f"/api/v1/employees/{employee_id}", headers=headers, json={"basic_minor": 400_000_00}
    )
    assert unchanged.status_code == 200
    history_again = client.get(f"/api/v1/employees/{employee_id}/history", headers=headers)
    assert len(history_again.json()) == 1


def test_termination_recorded_as_status_change_in_history() -> None:
    org_id = create_org()
    admin_email = "employees-admin5@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])

    employee_id = create_employee(org_id, employee_number="EMP-502")

    settlement = client.post(
        f"/api/v1/final-settlements/{employee_id}",
        headers=headers,
        json={
            "termination_date": "2026-06-01",
            "gratuity_minor": 0,
            "leave_days_paid_out": 0,
            "leave_payout_minor": 0,
        },
    )
    assert settlement.status_code == 201, settlement.text

    history = client.get(f"/api/v1/employees/{employee_id}/history", headers=headers)
    assert history.status_code == 200
    events = history.json()
    assert len(events) == 1
    assert events[0]["event_type"] == "status_change"
    assert events[0]["detail"] == {"from": "active", "to": "terminated"}
    assert events[0]["effective_date"] == "2026-06-01"

    employee = client.get(f"/api/v1/employees/{employee_id}", headers=headers)
    assert employee.json()["lifecycle_stage"] == "terminated"


def _admin_headers(org_id: uuid.UUID, email: str) -> dict[str, str]:
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    tokens = login_with_mfa(account_id, email, Role.ADMIN)
    return auth_headers(tokens["access_token"])


def test_get_bank_account_returns_null_when_none_set() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "bank-admin1@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-500")

    response = client.get(f"/api/v1/employees/{employee_id}/bank-account", headers=headers)
    assert response.status_code == 200
    assert response.json() is None


def test_admin_can_set_a_valid_bank_account_for_a_known_bank() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "bank-admin2@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-501")

    # First Bank (011), CBN's own published worked example.
    response = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "First Bank of Nigeria",
            "account_number": "0000014579",
            "account_name": "Ada Okafor",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verified"] is True

    get_response = client.get(f"/api/v1/employees/{employee_id}/bank-account", headers=headers)
    assert get_response.status_code == 200
    assert get_response.json()["account_number"] == "0000014579"


def test_invalid_check_digit_for_a_known_bank_is_rejected() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "bank-admin3@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-502")

    response = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "First Bank of Nigeria",
            "account_number": "0000014570",  # last digit mistyped
            "account_name": "Ada Okafor",
        },
    )
    assert response.status_code == 422


def test_unlisted_bank_skips_checksum_but_enforces_format() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "bank-admin4@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-503")

    ok = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "Some Small Fintech Bank",
            "account_number": "1234567890",
            "account_name": "Ada Okafor",
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["verified"] is False

    bad_format = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "Some Small Fintech Bank",
            "account_number": "12345",
            "account_name": "Ada Okafor",
        },
    )
    assert bad_format.status_code == 422


def test_upsert_replaces_the_prior_bank_account_not_a_second_row() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "bank-admin5@example.com")
    employee_id = create_employee(org_id, employee_number="EMP-504")

    client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "First Bank of Nigeria",
            "account_number": "0000014579",
            "account_name": "Ada Okafor",
        },
    )
    second = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "Guaranty Trust Bank",
            "account_number": "0000014579",
            "account_name": "Ada Okafor",
        },
    )
    assert second.status_code == 422  # not a valid GTBank (058) checksum

    replaced = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=headers,
        json={
            "bank_name": "Some Small Fintech Bank",
            "account_number": "1234567890",
            "account_name": "New Name",
        },
    )
    assert replaced.status_code == 200

    fetched = client.get(f"/api/v1/employees/{employee_id}/bank-account", headers=headers)
    assert fetched.json()["bank_name"] == "Some Small Fintech Bank"


def test_manager_sees_nulled_compensation_for_a_masked_report() -> None:
    org_id = create_org()
    admin_email = "mask-admin1@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    admin_headers = auth_headers(
        login_with_mfa(admin_account_id, admin_email, Role.ADMIN)["access_token"]
    )

    manager_email = "mask-manager1@example.com"
    manager_account_id = create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_id = create_employee(org_id, account_id=manager_account_id, employee_number="MGR-500")
    report_id = create_employee(org_id, employee_number="EMP-600", manager_id=manager_id)

    masked = client.patch(
        f"/api/v1/employees/{report_id}",
        headers=admin_headers,
        json={"salary_masked": True, "tax_half_shares": 3, "is_expatriate": True},
    )
    assert masked.status_code == 200
    assert masked.json()["salary_masked"] is True
    # Admin's own view is never masked, regardless of the flag.
    assert masked.json()["basic_minor"] is not None
    assert (masked.json()["tax_half_shares"], masked.json()["is_expatriate"]) == (3, True)

    manager_headers = auth_headers(login(manager_email)["access_token"])

    listing = client.get("/api/v1/employees", headers=manager_headers)
    assert listing.status_code == 200
    [report] = [e for e in listing.json() if e["id"] == str(report_id)]
    assert report["basic_minor"] is None
    assert report["housing_minor"] is None
    assert report["transport_minor"] is None
    assert report["other_earnings_minor"] is None
    assert report["annual_rent_paid_minor"] is None
    assert report["tax_half_shares"] is None
    assert report["is_expatriate"] is None

    get_response = client.get(f"/api/v1/employees/{report_id}", headers=manager_headers)
    assert get_response.status_code == 200
    assert get_response.json()["basic_minor"] is None


def test_manager_sees_real_compensation_for_an_unmasked_report() -> None:
    org_id = create_org()
    manager_email = "mask-manager2@example.com"
    manager_account_id = create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_id = create_employee(org_id, account_id=manager_account_id, employee_number="MGR-501")
    create_employee(org_id, employee_number="EMP-601", manager_id=manager_id)

    manager_headers = auth_headers(login(manager_email)["access_token"])
    listing = client.get("/api/v1/employees", headers=manager_headers)
    assert listing.status_code == 200
    assert listing.json()[0]["basic_minor"] is not None


def test_admin_and_payroll_manager_never_see_masked_compensation() -> None:
    org_id = create_org()
    admin_email = "mask-admin2@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    admin_headers = auth_headers(
        login_with_mfa(admin_account_id, admin_email, Role.ADMIN)["access_token"]
    )
    employee_id = create_employee(org_id, employee_number="EMP-602")

    client.patch(
        f"/api/v1/employees/{employee_id}", headers=admin_headers, json={"salary_masked": True}
    )

    get_response = client.get(f"/api/v1/employees/{employee_id}", headers=admin_headers)
    assert get_response.json()["basic_minor"] is not None

    listing = client.get("/api/v1/employees", headers=admin_headers)
    [record] = [e for e in listing.json() if e["id"] == str(employee_id)]
    assert record["basic_minor"] is not None


def test_employee_own_me_view_is_never_masked() -> None:
    org_id = create_org()
    admin_email = "mask-admin3@example.com"
    admin_account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    admin_headers = auth_headers(
        login_with_mfa(admin_account_id, admin_email, Role.ADMIN)["access_token"]
    )

    email = "mask-employee1@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    employee_id = create_employee(org_id, account_id=account_id, employee_number="EMP-603")
    client.patch(
        f"/api/v1/employees/{employee_id}", headers=admin_headers, json={"salary_masked": True}
    )

    tokens = login(email)
    me = client.get("/api/v1/employees/me", headers=auth_headers(tokens["access_token"]))
    assert me.status_code == 200
    assert me.json()["basic_minor"] is not None


def test_manager_cannot_set_salary_masked_flag() -> None:
    org_id = create_org()
    manager_email = "mask-manager3@example.com"
    manager_account_id = create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_id = create_employee(org_id, account_id=manager_account_id, employee_number="MGR-502")
    report_id = create_employee(org_id, employee_number="EMP-604", manager_id=manager_id)

    manager_headers = auth_headers(login(manager_email)["access_token"])
    response = client.patch(
        f"/api/v1/employees/{report_id}", headers=manager_headers, json={"salary_masked": True}
    )
    assert response.status_code == 403


def test_non_manage_role_cannot_set_bank_account() -> None:
    org_id = create_org()
    email = "bank-employee@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    employee_id = create_employee(org_id, account_id=account_id, employee_number="EMP-505")
    tokens = login(email)

    response = client.put(
        f"/api/v1/employees/{employee_id}/bank-account",
        headers=auth_headers(tokens["access_token"]),
        json={
            "bank_name": "First Bank of Nigeria",
            "account_number": "0000014579",
            "account_name": "Ada Okafor",
        },
    )
    assert response.status_code == 403


def test_bulk_import_creates_valid_rows_and_reports_invalid_ones() -> None:
    org_id = create_org()
    admin_email = "bulk-import-admin@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)

    csv_content = (
        "employee_number,full_name,state_of_residence,employment_type,date_of_joining,"
        "basic_minor,housing_minor,transport_minor\n"
        "EMP-B01,Bisi Adeyemi,Lagos,permanent,2026-01-01,30000000,15000000,5000000\n"
        # Missing required state_of_residence — should fail validation.
        "EMP-B02,No State,,permanent,2026-01-01,30000000,15000000,5000000\n"
        "EMP-B03,Chidi Eze,Abuja,fixed_term,2026-02-01,25000000,10000000,4000000\n"
    )

    response = client.post(
        "/api/v1/employees/bulk-import",
        headers=auth_headers(tokens["access_token"]),
        json={"csv_content": csv_content},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert {e["employee_number"] for e in body["created"]} == {"EMP-B01", "EMP-B03"}
    assert len(body["row_errors"]) == 1
    assert body["row_errors"][0]["employee_number"] == "EMP-B02"
    assert body["row_errors"][0]["row"] == 3

    list_response = client.get("/api/v1/employees", headers=auth_headers(tokens["access_token"]))
    imported_numbers = {e["employee_number"] for e in list_response.json()}
    assert {"EMP-B01", "EMP-B03"}.issubset(imported_numbers)
    assert "EMP-B02" not in imported_numbers


def test_bulk_import_reports_duplicate_employee_number_as_a_row_error() -> None:
    org_id = create_org()
    admin_email = "bulk-import-dupe-admin@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)
    create_employee(org_id, employee_number="EMP-DUP")

    csv_content = (
        "employee_number,full_name,state_of_residence,employment_type,date_of_joining,"
        "basic_minor,housing_minor,transport_minor\n"
        "EMP-DUP,Someone Else,Lagos,permanent,2026-01-01,30000000,15000000,5000000\n"
    )

    response = client.post(
        "/api/v1/employees/bulk-import",
        headers=auth_headers(tokens["access_token"]),
        json={"csv_content": csv_content},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == []
    assert len(body["row_errors"]) == 1
    assert body["row_errors"][0]["employee_number"] == "EMP-DUP"


def test_bulk_import_accepts_bom_untidy_headers_and_blank_optional_cells() -> None:
    org_id = create_org()
    admin_email = "bulk-import-bom-admin@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)

    # Excel's "CSV UTF-8" export starts with a byte-order mark; headers may
    # carry stray spaces or capitals, and optional columns may be left blank.
    csv_content = (
        "﻿ Employee_Number ,FULL_NAME,state_of_residence,employment_type,date_of_joining,"
        "basic_minor,housing_minor,transport_minor,email,manager_id,contract_end_date\n"
        "EMP-C01,Funke Bello,Lagos,permanent,2026-01-01,30000000,15000000,5000000,,,\n"
        "EMP-C02,Emeka Obi,Enugu,permanent,2026-03-01,20000000,8000000,3000000,"
        "emeka@example.com,,\n"
    )

    response = client.post(
        "/api/v1/employees/bulk-import",
        headers=auth_headers(tokens["access_token"]),
        json={"csv_content": csv_content},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["row_errors"] == []
    created = {e["employee_number"]: e for e in body["created"]}
    assert set(created) == {"EMP-C01", "EMP-C02"}
    assert created["EMP-C01"]["full_name"] == "Funke Bello"
    assert created["EMP-C01"]["email"] is None
    assert created["EMP-C01"]["manager_id"] is None


def test_bulk_import_rejects_duplicate_headers_before_creating_anyone() -> None:
    org_id = create_org()
    admin_email = "bulk-import-dupe-header-admin@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)

    csv_content = (
        "employee_number,full_name,Full_Name,state_of_residence,employment_type,"
        "date_of_joining,basic_minor,housing_minor,transport_minor\n"
        "EMP-D01,One,Two,Lagos,permanent,2026-01-01,30000000,15000000,5000000\n"
    )

    response = client.post(
        "/api/v1/employees/bulk-import",
        headers=auth_headers(tokens["access_token"]),
        json={"csv_content": csv_content},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == []
    assert len(body["row_errors"]) == 1
    assert body["row_errors"][0]["row"] == 1
    assert "duplicate" in body["row_errors"][0]["error"].lower()


def test_bulk_import_row_error_names_the_failing_field() -> None:
    org_id = create_org()
    admin_email = "bulk-import-field-admin@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)

    csv_content = (
        "employee_number,full_name,state_of_residence,employment_type,date_of_joining,"
        "basic_minor,housing_minor,transport_minor\n"
        "EMP-E01,Bad Date,Lagos,permanent,not-a-date,30000000,15000000,5000000\n"
    )

    response = client.post(
        "/api/v1/employees/bulk-import",
        headers=auth_headers(tokens["access_token"]),
        json={"csv_content": csv_content},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == []
    assert body["row_errors"][0]["employee_number"] == "EMP-E01"
    assert body["row_errors"][0]["error"].startswith("date_of_joining:")


def test_employee_role_cannot_bulk_import() -> None:
    org_id = create_org()
    email = "bulk-import-employee@example.com"
    account_id = create_account_with_membership(org_id, Role.EMPLOYEE, email=email)
    create_employee(org_id, account_id=account_id)
    tokens = login(email)

    response = client.post(
        "/api/v1/employees/bulk-import",
        headers=auth_headers(tokens["access_token"]),
        json={"csv_content": "employee_number\nEMP-X\n"},
    )
    assert response.status_code == 403


def test_create_employee_accepts_origin_state_and_branch() -> None:
    org_id = create_org()
    admin_email = "employee-gaps-admin@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])

    branch = client.post(
        "/api/v1/branches", headers=headers, json={"name": "Lekki Office", "state": "Lagos"}
    )
    assert branch.status_code == 201, branch.text
    branch_id = branch.json()["id"]

    response = client.post(
        "/api/v1/employees",
        headers=headers,
        json={
            "employee_number": "EMP-700",
            "full_name": "Tari Amadi",
            "state_of_residence": "Lagos",
            "state_of_origin": "Rivers",
            "employment_type": "permanent",
            "date_of_joining": "2025-01-01",
            "basic_minor": 30000000,
            "housing_minor": 15000000,
            "transport_minor": 5000000,
            "branch_id": branch_id,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["state_of_origin"] == "Rivers"
    assert body["branch_id"] == branch_id
    # No photo uploaded yet — see test_api_employee_photos.py for the
    # upload/delete lifecycle (photo_url is a minted signed URL, never a
    # plain settable field, once a photo exists).
    assert body["photo_url"] is None


def test_update_employee_sets_origin_state_and_branch() -> None:
    org_id = create_org()
    admin_email = "employee-gaps-admin2@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=admin_email)
    tokens = login_with_mfa(account_id, admin_email, Role.ADMIN)
    headers = auth_headers(tokens["access_token"])
    employee_id = create_employee(org_id, employee_number="EMP-701")

    branch = client.post(
        "/api/v1/branches", headers=headers, json={"name": "Ikeja Office", "state": "Lagos"}
    )
    assert branch.status_code == 201, branch.text
    branch_id = branch.json()["id"]

    update = client.patch(
        f"/api/v1/employees/{employee_id}",
        headers=headers,
        json={
            "state_of_origin": "Enugu",
            "branch_id": branch_id,
        },
    )
    assert update.status_code == 200, update.text
    body = update.json()
    assert body["state_of_origin"] == "Enugu"
    assert body["branch_id"] == branch_id


def test_an_employee_created_with_the_minimum_can_be_completed_later() -> None:
    """Everything recorded at creation can be filled in or corrected
    afterwards: pay, tax and pension details, personal and contact details."""
    org_id = create_org()
    headers = _admin_headers(org_id, "employee-complete-admin@example.com")
    created = client.post(
        "/api/v1/employees",
        headers=headers,
        json={
            "employee_number": "EMP-MIN-1",
            "full_name": "Minimal Record",
            "state_of_residence": "Lagos",
            "employment_type": "permanent",
            "date_of_joining": "2026-01-05",
            "basic_minor": 200_000_00,
            "housing_minor": 50_000_00,
            "transport_minor": 20_000_00,
        },
    )
    assert created.status_code == 201, created.text
    employee_id = created.json()["id"]
    assert created.json()["tin"] is None

    changes = {
        "employee_number": "EMP-0042",
        "full_name": "Amaka Completed Record",
        "employment_type": "fixed_term",
        "date_of_joining": "2026-02-02",
        "basic_minor": 400_000_00,
        "housing_minor": 150_000_00,
        "transport_minor": 50_000_00,
        "other_earnings_minor": 10_000_00,
        "annual_rent_paid_minor": 1_200_000_00,
        "tin": "23456789-0001",
        "pfa_name": "Stanbic IBTC Pension Managers",
        "rsa_pin": "PEN100012345678",
        "nhf_number": "NHF-778899",
        "date_of_birth": "1990-04-12",
        "gender": "female",
        "nationality": "Nigerian",
        "marital_status": "married",
        "email": "amaka@example.com",
        "phone": "+2348012345678",
        "residential_address": "4 Bode Thomas Street, Surulere, Lagos",
        "next_of_kin_name": "Chidi Okafor",
        "next_of_kin_phone": "+2348098765432",
        "job_title": "Accounts Officer",
    }
    updated = client.patch(f"/api/v1/employees/{employee_id}", headers=headers, json=changes)
    assert updated.status_code == 200, updated.text
    fetched = client.get(f"/api/v1/employees/{employee_id}", headers=headers).json()
    for field, value in changes.items():
        assert fetched[field] == value, field

    # A pay change is kept in the employee's history.
    history = client.get(f"/api/v1/employees/{employee_id}/history", headers=headers).json()
    assert any(event["event_type"] == "compensation_change" for event in history)

    # Optional details can be cleared; a blank one is stored as not recorded.
    cleared = client.patch(
        f"/api/v1/employees/{employee_id}", headers=headers, json={"phone": "", "gender": None}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["phone"] is None
    assert cleared.json()["gender"] is None


def test_an_employees_required_details_cant_be_emptied_or_duplicated() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "employee-required-admin@example.com")
    first = create_employee(org_id, employee_number="EMP-REQ-1")
    create_employee(org_id, employee_number="EMP-REQ-2")

    emptied = client.patch(
        f"/api/v1/employees/{first}", headers=headers, json={"full_name": None, "basic_minor": None}
    )
    assert emptied.status_code == 422
    assert "basic_minor" in emptied.json()["detail"]

    negative = client.patch(f"/api/v1/employees/{first}", headers=headers, json={"basic_minor": -1})
    assert negative.status_code == 422

    duplicate = client.patch(
        f"/api/v1/employees/{first}", headers=headers, json={"employee_number": "EMP-REQ-2"}
    )
    assert duplicate.status_code == 409
    assert "EMP-REQ-2" in duplicate.json()["detail"]


def test_a_line_manager_doesnt_see_a_reports_personal_details() -> None:
    org_id = create_org()
    headers = _admin_headers(org_id, "employee-personal-admin@example.com")
    manager_email = "employee-personal-manager@example.com"
    manager_account = create_account_with_membership(org_id, Role.MANAGER, email=manager_email)
    manager_id = create_employee(org_id, account_id=manager_account, employee_number="EMP-MGR-1")
    report = create_employee(org_id, employee_number="EMP-REP-1", manager_id=manager_id)
    client.patch(
        f"/api/v1/employees/{report}",
        headers=headers,
        json={"phone": "+2348011112222", "date_of_birth": "1991-03-04"},
    )

    as_admin = client.get(f"/api/v1/employees/{report}", headers=headers).json()
    assert as_admin["phone"] == "+2348011112222"

    manager_headers = auth_headers(
        login_with_mfa(manager_account, manager_email, Role.MANAGER)["access_token"]
    )
    as_manager = client.get(f"/api/v1/employees/{report}", headers=manager_headers)
    assert as_manager.status_code == 200, as_manager.text
    assert as_manager.json()["phone"] is None
    assert as_manager.json()["date_of_birth"] is None
    listed = client.get("/api/v1/employees", headers=manager_headers).json()
    assert all(employee["phone"] is None for employee in listed)
