"""Tax codes (audit Phase 10): a catalogue that references rates kept in the
compliance rules and never stores one, with GL accounts from the posting
account mappings."""

import uuid

from sqlalchemy import select

from app.compliance.versions.ng_2026_1 import NG_2026_1
from app.core.db import tenant_session
from app.domain.accounting.vat import standard_vat_rate_ppm
from app.models import Role
from app.models.audit_log import AuditLog
from app.models.organisation import Organisation
from app.services.posting import today_lagos
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
)

BASE = "/api/v1/tax-codes"


def _member(org_id: uuid.UUID, role: Role, email: str) -> dict[str, str]:
    create_account_with_membership(org_id, role, email=email)
    return auth_headers(login(email)["access_token"])


def _seeded_admin(org_id: uuid.UUID, email: str) -> dict[str, str]:
    headers = _member(org_id, Role.ADMIN, email)
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code == 200, seeded.text
    return headers


def _create(headers: dict[str, str], **body: object) -> dict:
    response = client.post(BASE, headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_codes_resolve_their_rates_from_the_rules_and_accounts_from_the_mappings() -> None:
    org_id = create_org()
    headers = _seeded_admin(org_id, "tax-codes-admin@example.com")

    vat = _create(headers, code="VAT-STD", name="VAT standard", kind="vat", treatment="standard")
    assert (vat["treatment"], vat["rule_category"], vat["is_active"]) == ("standard", None, True)
    assert vat["purchase_account"]["role"] == "VAT_INPUT"
    assert vat["purchase_account"]["account_code"] == "vat_receivable"
    assert vat["sales_account"]["role"] == "VAT_OUTPUT"
    assert vat["sales_account"]["account_code"] == "vat_payable"
    rate = vat["current_rate"]
    assert (rate["status"], rate["source"], rate["country_code"]) == (
        "sourced",
        "standard_vat_rates",
        "NG",
    )
    assert rate["rate_ppm"] == standard_vat_rate_ppm("NG", today_lagos())
    assert rate["on"] == today_lagos().isoformat()

    wht = _create(
        headers, code="WHT-SVC", name="WHT on services", kind="wht", rule_category=" Services "
    )
    assert (wht["treatment"], wht["rule_category"]) == (None, "services")
    assert wht["purchase_account"]["account_code"] == "wht_payable"
    # No mapping and no default account for WHT_RECEIVABLE: shown as such.
    assert wht["sales_account"] == {
        "role": "WHT_RECEIVABLE",
        "mapped": False,
        "chart_account_id": None,
        "account_code": None,
        "account_number": None,
        "account_name": None,
    }
    assert wht["current_rate"]["rate_ppm"] == NG_2026_1.wht.rate_for("services")
    assert wht["current_rate"]["rule_set_id"] == NG_2026_1.id

    zero = _create(headers, code="VAT-ZERO", name="Zero-rated", kind="vat", treatment="zero_rated")
    assert (zero["current_rate"]["status"], zero["current_rate"]["rate_ppm"]) == ("by_treatment", 0)

    listed = client.get(BASE, headers=headers)
    assert listed.status_code == 200, listed.text
    assert [item["code"] for item in listed.json()] == ["VAT-STD", "VAT-ZERO", "WHT-SVC"]

    options = client.get(f"{BASE}/options", headers=headers)
    assert options.status_code == 200, options.text
    assert options.json() == {
        "country_code": "NG",
        "vat_treatments": ["standard", "zero_rated", "exempt", "out_of_scope"],
        "wht_categories": ["goods", "services"],
    }

    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        event = db.scalar(
            select(AuditLog).where(AuditLog.org_id == org_id, AuditLog.action == "tax_code.create")
        )
        assert event is not None


def test_resolving_for_another_country_or_date_says_when_nothing_sources_a_rate() -> None:
    org_id = create_org()
    headers = _seeded_admin(org_id, "tax-codes-resolve@example.com")
    vat = _create(headers, code="VAT", name="VAT", kind="vat", treatment="standard")
    wht = _create(headers, code="WHT-GOODS", name="WHT goods", kind="wht", rule_category="goods")

    ghana = client.get(f"{BASE}/{vat['id']}/rate", headers=headers, params={"country": "gh"})
    assert ghana.status_code == 200, ghana.text
    assert ghana.json()["country_code"] == "GH"
    assert (ghana.json()["status"], ghana.json()["rate_ppm"]) == ("unavailable", None)
    assert ghana.json()["reference"].startswith("No sourced standard VAT rate for Ghana")

    early = client.get(f"{BASE}/{wht['id']}/rate", headers=headers, params={"on": "2025-12-31"})
    assert early.status_code == 200, early.text
    assert (early.json()["status"], early.json()["on"]) == ("unavailable", "2025-12-31")

    in_force = client.get(f"{BASE}/{wht['id']}/rate", headers=headers, params={"on": "2026-03-01"})
    assert in_force.json()["rate_ppm"] == NG_2026_1.wht.rate_for("goods")

    unknown = client.get(f"{BASE}/{vat['id']}/rate", headers=headers, params={"country": "US"})
    assert unknown.status_code == 400
    missing = client.get(f"{BASE}/{uuid.uuid4()}/rate", headers=headers)
    assert missing.status_code == 404


def test_a_ghanaian_organisation_sees_no_sourced_standard_rate() -> None:
    org_id = uuid.uuid4()
    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        db.add(Organisation(id=org_id, name="Accra Traders Ltd", country_code="GH"))
    headers = _seeded_admin(org_id, "tax-codes-ghana@example.com")
    vat = _create(headers, code="VAT", name="VAT", kind="vat", treatment="standard")
    assert vat["current_rate"]["status"] == "unavailable"
    assert vat["current_rate"]["country_code"] == "GH"
    exempt = _create(headers, code="VAT-EX", name="Exempt", kind="vat", treatment="exempt")
    assert exempt["current_rate"]["status"] == "by_treatment"


def test_a_rate_can_never_be_sent_and_definitions_are_checked() -> None:
    org_id = create_org()
    headers = _seeded_admin(org_id, "tax-codes-validation@example.com")

    with_rate = client.post(
        BASE,
        headers=headers,
        json={"code": "VAT", "name": "VAT", "kind": "vat", "treatment": "standard", "rate_ppm": 1},
    )
    assert with_rate.status_code == 422

    cases = [
        ({"kind": "vat"}, "needs a treatment"),
        ({"kind": "vat", "treatment": "standard", "rule_category": "goods"}, "no withholding"),
        ({"kind": "wht", "rule_category": "royalties"}, "needs a category"),
        ({"kind": "wht", "rule_category": "goods", "treatment": "exempt"}, "no VAT treatment"),
        ({"kind": "vat", "treatment": "standard", "sales_role": "WHT_PAYABLE"}, "can't post"),
    ]
    for body, message in cases:
        response = client.post(BASE, headers=headers, json={"code": "X1", "name": "X", **body})
        assert response.status_code == 400, response.text
        assert message in response.json()["detail"]

    _create(headers, code="VAT", name="VAT", kind="vat", treatment="standard")
    same_code = client.post(
        BASE,
        headers=headers,
        json={"code": "VAT", "name": "Other", "kind": "vat", "treatment": "exempt"},
    )
    assert same_code.status_code == 409
    same_name = client.post(
        BASE,
        headers=headers,
        json={"code": "VAT2", "name": "vat", "kind": "vat", "treatment": "exempt"},
    )
    assert same_name.status_code == 409


def test_deactivating_keeps_the_code_listed_and_resolvable() -> None:
    org_id = create_org()
    headers = _seeded_admin(org_id, "tax-codes-deactivate@example.com")
    code = _create(headers, code="WHT", name="WHT services", kind="wht", rule_category="services")

    response = client.post(f"{BASE}/{code['id']}/deactivate", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is False
    assert response.json()["deactivated_at"] is not None
    again = client.post(f"{BASE}/{code['id']}/deactivate", headers=headers)
    assert again.status_code == 409

    assert client.get(BASE, headers=headers, params={"active": "true"}).json() == []
    assert [c["code"] for c in client.get(BASE, headers=headers).json()] == ["WHT"]
    rate = client.get(f"{BASE}/{code['id']}/rate", headers=headers)
    assert rate.status_code == 200
    assert rate.json()["status"] == "sourced"
    assert client.post(f"{BASE}/{uuid.uuid4()}/deactivate", headers=headers).status_code == 404

    with tenant_session(org_id, uuid.uuid4(), "admin") as db:
        event = db.scalar(
            select(AuditLog).where(
                AuditLog.org_id == org_id, AuditLog.action == "tax_code.deactivate"
            )
        )
        assert event is not None
        assert event.entity_id == uuid.UUID(code["id"])


def test_accounting_roles_read_codes_and_only_tax_settings_managers_change_them() -> None:
    org_id = create_org()
    admin = _seeded_admin(org_id, "tax-codes-perm-admin@example.com")
    code = _create(admin, code="VAT", name="VAT", kind="vat", treatment="standard")

    for role in (Role.ACCOUNTANT, Role.PAYROLL_MANAGER, Role.AUDITOR):
        headers = _member(org_id, role, f"tax-codes-perm-{role.value}@example.com")
        assert client.get(BASE, headers=headers).status_code == 200
        assert client.get(f"{BASE}/{code['id']}/rate", headers=headers).status_code == 200
        create = client.post(
            BASE,
            headers=headers,
            json={"code": "VAT-EX", "name": "Exempt", "kind": "vat", "treatment": "exempt"},
        )
        assert create.status_code == 403
        assert client.post(f"{BASE}/{code['id']}/deactivate", headers=headers).status_code == 403

    employee = _member(org_id, Role.EMPLOYEE, "tax-codes-perm-employee@example.com")
    assert client.get(BASE, headers=employee).status_code == 403


def test_another_organisation_cannot_see_or_change_a_code() -> None:
    first = create_org()
    first_admin = _seeded_admin(first, "tax-codes-tenant-a@example.com")
    code = _create(first_admin, code="VAT", name="VAT", kind="vat", treatment="standard")

    second = create_org()
    second_admin = _seeded_admin(second, "tax-codes-tenant-b@example.com")
    assert client.get(BASE, headers=second_admin).json() == []
    assert client.get(f"{BASE}/{code['id']}/rate", headers=second_admin).status_code == 404
    assert client.post(f"{BASE}/{code['id']}/deactivate", headers=second_admin).status_code == 404
    # The same code can exist in another organisation.
    _create(second_admin, code="VAT", name="VAT", kind="vat", treatment="standard")
