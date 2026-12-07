"""The 20261208expensecategory backfill, run as the migration runs it."""

import importlib.util
import os
import uuid
from pathlib import Path
from types import ModuleType

from sqlalchemy import create_engine, text

from tests.integration.api_helpers import client, create_org
from tests.integration.test_api_expense_claim_categories import (
    _category,
    _claim,
    _employee_headers,
    _expense_account,
    _manager_headers,
)

_MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20261208_expense_claim_categories.py"
)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("expense_category_migration", _MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_links_only_unambiguous_name_matches() -> None:
    org_id = create_org()
    manager = _manager_headers(org_id)
    employee = _employee_headers(org_id)

    # Claims and limits made before the organisation had any categories.
    claims = {}
    for text_value in ("travel", "Meals", "Fuel", "Fees", "Parking"):
        response = _claim(employee, category=text_value)
        assert response.status_code == 201, response.text
        assert response.json()["accounting_category_id"] is None
        claims[text_value] = response.json()["id"]
    limits = {}
    for text_value in ("Travel", "travel", "Meals"):
        response = client.put(
            f"/api/v1/expenses/policy-limits/{text_value}",
            headers=manager,
            json={"max_amount_minor": 100_000_00},
        )
        assert response.status_code == 200, response.text
        limits[text_value] = response.json()["id"]

    account = _expense_account(manager, "General expense")
    travel = _category(manager, code="EXP-001", name="Travel", chart_account_id=account["id"])
    meals = _category(manager, code="EXP-002", name="Meals", chart_account_id=account["id"])
    # Two categories whose names differ only in case: ambiguous.
    _category(manager, code="EXP-003", name="Fuel", chart_account_id=account["id"])
    _category(manager, code="EXP-004", name="FUEL", chart_account_id=account["id"])
    revenue = next(
        row
        for row in client.get("/api/v1/chart-of-accounts", headers=manager).json()
        if row["code"] == "revenue"
    )
    # An income category is never an expense claim's category.
    _category(
        manager, code="INC-001", name="Fees", chart_account_id=revenue["id"], category_type="income"
    )

    migration = _migration()
    engine = create_engine(
        os.environ.get(
            "TEST_ADMIN_DATABASE_URL",
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/plutus_test",
        )
    )
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                conn.execute(text(migration.BACKFILL_EXPENSES))
                conn.execute(text(migration.BACKFILL_POLICY_LIMITS))
                linked_claims = {
                    str(row.id): row.accounting_category_id
                    for row in conn.execute(
                        text("SELECT id, accounting_category_id FROM expenses WHERE org_id = :o"),
                        {"o": org_id},
                    )
                }
                linked_limits = {
                    str(row.id): row.accounting_category_id
                    for row in conn.execute(
                        text(
                            "SELECT id, accounting_category_id FROM expense_policy_limits "
                            "WHERE org_id = :o"
                        ),
                        {"o": org_id},
                    )
                }
            finally:
                transaction.rollback()
    finally:
        engine.dispose()

    assert linked_claims == {
        claims["travel"]: uuid.UUID(travel["id"]),
        claims["Meals"]: uuid.UUID(meals["id"]),
        claims["Fuel"]: None,
        claims["Fees"]: None,
        claims["Parking"]: None,
    }
    # "Travel" and "travel" both match the Travel category, which can take
    # only one limit: neither is linked.
    assert linked_limits == {
        limits["Travel"]: None,
        limits["travel"]: None,
        limits["Meals"]: uuid.UUID(meals["id"]),
    }
