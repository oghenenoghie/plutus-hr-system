import uuid
from datetime import date
from typing import Any

from sqlalchemy import select

from app.core.db import tenant_session
from app.domain.accounting.posting_rules import PostingLine
from app.models import JournalEntry, JournalSourceType, LedgerEntry, Role
from app.services.posting import post_journal
from tests.integration.api_helpers import (
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login_with_mfa,
)

YEAR = "/api/v1/accounting-periods/fiscal-years/2026"


def _admin(*, retained_earnings: bool = True) -> tuple[uuid.UUID, uuid.UUID, dict[str, str]]:
    org_id = create_org()
    email = f"year-end-{uuid.uuid4().hex}@example.com"
    account_id = create_account_with_membership(org_id, Role.ADMIN, email=email)
    headers = auth_headers(login_with_mfa(account_id, email, Role.ADMIN)["access_token"])
    seeded = client.post("/api/v1/chart-of-accounts/seed-defaults", headers=headers)
    assert seeded.status_code in (200, 201), seeded.text
    if retained_earnings:
        created = client.post(
            "/api/v1/chart-of-accounts",
            headers=headers,
            json={"name": "Retained Earnings", "type": "equity", "code": "retained_earnings"},
        )
        assert created.status_code == 201, created.text
    return org_id, account_id, headers


def _member(org_id: uuid.UUID, role: Role) -> dict[str, str]:
    email = f"year-end-{role.value}-{uuid.uuid4().hex}@example.com"
    account_id = create_account_with_membership(org_id, role, email=email)
    return auth_headers(login_with_mfa(account_id, email, role)["access_token"])


def _post(
    org_id: uuid.UUID, account_id: uuid.UUID, entry_date: date, *lines: tuple[str, int, int]
) -> None:
    with tenant_session(org_id, account_id, Role.ADMIN) as db:
        post_journal(
            db,
            org_id=org_id,
            entry_date=entry_date,
            source_type=JournalSourceType.MANUAL_JOURNAL,
            source_id=uuid.uuid4(),
            source_event="test.year_end",
            description="Year-end close test activity",
            lines=[
                PostingLine(account=account, debit_minor=debit, credit_minor=credit)
                for account, debit, credit in lines
            ],
            actor_account_id=account_id,
        )


def _year_of_trading(org_id: uuid.UUID, account_id: uuid.UUID) -> None:
    """1,000,000 of sales and 400,000 of expenses in 2026: a 600,000 profit."""
    _post(
        org_id,
        account_id,
        date(2026, 3, 10),
        ("cash", 1_000_000_00, 0),
        ("revenue", 0, 1_000_000_00),
    )
    _post(
        org_id,
        account_id,
        date(2026, 6, 15),
        ("contractor_expense", 400_000_00, 0),
        ("cash", 0, 400_000_00),
    )


def _periods(headers: dict[str, str], fiscal_year: int = 2026) -> list[dict[str, Any]]:
    generated = client.post(
        "/api/v1/accounting-periods/generate",
        headers=headers,
        json={"fiscal_year": fiscal_year, "start_month": 1},
    )
    assert generated.status_code == 201, generated.text
    periods: list[dict[str, Any]] = generated.json()
    return periods


def _close_periods(headers: dict[str, str], periods: list[dict[str, Any]]) -> None:
    for period in periods:
        closed = client.post(f"/api/v1/accounting-periods/{period['id']}/close", headers=headers)
        assert closed.status_code == 200, closed.text


def _period_states(headers: dict[str, str], fiscal_year: int = 2026) -> list[dict[str, Any]]:
    """Each period's status and who closed or reopened it, when and why
    (updated_at left out: the close touches the last period's row)."""
    listed = client.get(
        "/api/v1/accounting-periods", headers=headers, params={"fiscal_year": fiscal_year}
    )
    assert listed.status_code == 200, listed.text
    return [
        {key: value for key, value in period.items() if key != "updated_at"}
        for period in listed.json()
    ]


def _balance_sheet(headers: dict[str, str], as_of: str = "2026-12-31") -> dict[str, Any]:
    sheet = client.get(
        "/api/v1/financial-statements/balance-sheet", headers=headers, params={"as_of": as_of}
    )
    assert sheet.status_code == 200, sheet.text
    body: dict[str, Any] = sheet.json()
    return body


def _income_statement(headers: dict[str, str]) -> dict[str, Any]:
    statement = client.get(
        "/api/v1/financial-statements/income-statement",
        headers=headers,
        params={"from_date": "2026-01-01", "to_date": "2026-12-31"},
    )
    assert statement.status_code == 200, statement.text
    body: dict[str, Any] = statement.json()
    return body


def _equity(sheet: dict[str, Any]) -> dict[str, int]:
    return {line["account"]: line["balance_minor"] for line in sheet["equity"]}


def _journal(org_id: uuid.UUID, account_id: uuid.UUID, journal_id: str) -> tuple[Any, ...]:
    with tenant_session(org_id, account_id, Role.ADMIN) as db:
        journal = db.get(JournalEntry, uuid.UUID(journal_id))
        assert journal is not None
        lines = db.execute(
            select(LedgerEntry.account, LedgerEntry.debit_minor, LedgerEntry.credit_minor)
            .where(LedgerEntry.journal_entry_id == journal.id)
            .order_by(LedgerEntry.account)
        ).all()
        return (
            journal.entry_date,
            journal.source_type,
            journal.source_event,
            [tuple(line) for line in lines],
        )


def test_year_end_close_moves_profit_to_retained_earnings_and_reopen_undoes_it() -> None:
    org_id, account_id, headers = _admin()
    _year_of_trading(org_id, account_id)
    periods = _periods(headers)
    _close_periods(headers, periods)
    closed_periods = _period_states(headers)

    before_sheet = _balance_sheet(headers)
    before_income = _income_statement(headers)
    assert before_sheet["balanced"] is True
    assert before_sheet["profit_and_loss_reserve_minor"] == 600_000_00
    assert before_income["net_income_minor"] == 600_000_00
    assert client.get(YEAR, headers=headers).json()["closed"] is False

    closed = client.post(f"{YEAR}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    body = closed.json()
    assert body["profit_minor"] == 600_000_00
    assert body["closed"] is True
    assert body["closed_period_count"] == 12
    assert body["start_date"] == "2026-01-01"
    assert body["end_date"] == "2026-12-31"

    # One journal, dated the year's last day, zeroing revenue and expenses.
    assert _journal(org_id, account_id, body["closing_journal_id"]) == (
        date(2026, 12, 31),
        JournalSourceType.YEAR_END_CLOSE,
        "year_end_close:FY2026:1",
        [
            ("contractor_expense", 0, 400_000_00),
            ("retained_earnings", 0, 600_000_00),
            ("revenue", 1_000_000_00, 0),
        ],
    )
    # The periods are as they were: the close opened December only for
    # its own posting.
    assert _period_states(headers) == closed_periods

    # The profit now sits in retained earnings, not the on-the-fly reserve,
    # and the sheet still balances on the same net assets.
    after_sheet = _balance_sheet(headers)
    assert after_sheet["balanced"] is True
    assert after_sheet["profit_and_loss_reserve_minor"] == 0
    assert _equity(after_sheet)["retained_earnings"] == 600_000_00
    assert after_sheet["net_assets_minor"] == before_sheet["net_assets_minor"]
    assert after_sheet["total_equity_minor"] == before_sheet["total_equity_minor"]
    # Before the year end the closing journal doesn't apply yet.
    assert _balance_sheet(headers, "2026-12-30")["profit_and_loss_reserve_minor"] == 600_000_00

    # The closed year still reports exactly what it earned and spent.
    assert _income_statement(headers) == before_income
    analytics = client.get(
        "/api/v1/analytics/financial",
        headers=headers,
        params={"date_from": "2026-01-01", "date_to": "2026-12-31"},
    )
    assert analytics.status_code == 200, analytics.text
    kpis = {metric["key"]: metric["value"] for metric in analytics.json()["kpis"]}
    assert kpis["revenue"] == 1_000_000_00
    assert kpis["expenses"] == 400_000_00

    twice = client.post(f"{YEAR}/close", headers=headers)
    assert twice.status_code == 409
    assert "already closed" in twice.json()["detail"]

    for period in (periods[2], periods[-1]):
        reopened_period = client.post(
            f"/api/v1/accounting-periods/{period['id']}/reopen",
            headers=headers,
            json={"reason": "Post a late adjustment"},
        )
        assert reopened_period.status_code == 409
        assert "reopen the fiscal year first" in reopened_period.json()["detail"]

    reopened = client.post(
        f"{YEAR}/reopen", headers=headers, json={"reason": "Auditor adjustment to December"}
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["closed"] is False
    assert reopened.json()["closing_journal_id"] is None
    assert reopened.json()["closed_period_count"] == 12

    # Reopening restores exactly the state before the close.
    assert _balance_sheet(headers) == before_sheet
    assert _income_statement(headers) == before_income
    assert _period_states(headers) == closed_periods

    again_reopen = client.post(
        f"{YEAR}/reopen", headers=headers, json={"reason": "Auditor adjustment to December"}
    )
    assert again_reopen.status_code == 409
    assert "is not closed" in again_reopen.json()["detail"]

    # A late adjustment in December, then the year closes again with the
    # new profit.
    december = client.post(
        f"/api/v1/accounting-periods/{periods[-1]['id']}/reopen",
        headers=headers,
        json={"reason": "Post a late adjustment"},
    )
    assert december.status_code == 200, december.text
    _post(
        org_id,
        account_id,
        date(2026, 12, 20),
        ("contractor_expense", 50_000_00, 0),
        ("cash", 0, 50_000_00),
    )
    _close_periods(headers, periods[-1:])
    again = client.post(f"{YEAR}/close", headers=headers)
    assert again.status_code == 200, again.text
    assert again.json()["profit_minor"] == 550_000_00
    assert _journal(org_id, account_id, again.json()["closing_journal_id"])[2] == (
        "year_end_close:FY2026:2"
    )
    assert _equity(_balance_sheet(headers))["retained_earnings"] == 550_000_00
    assert _income_statement(headers)["net_income_minor"] == 550_000_00

    status = client.get(YEAR, headers=headers)
    assert status.status_code == 200, status.text
    assert status.json()["closed"] is True
    assert status.json()["closing_journal_id"] == again.json()["closing_journal_id"]

    log = client.get(
        "/api/v1/audit-log", headers=headers, params={"entity_type": "fiscal_year"}
    ).json()
    actions = [entry["action"] for entry in log]
    assert actions.count("fiscal_year.close") == 2
    assert actions.count("fiscal_year.reopen") == 1
    reopen_entry = next(entry for entry in log if entry["action"] == "fiscal_year.reopen")
    assert reopen_entry["event_metadata"]["reversed_journal_id"] == body["closing_journal_id"]


def test_year_end_close_refuses_while_any_period_is_open() -> None:
    org_id, account_id, headers = _admin()
    _year_of_trading(org_id, account_id)
    periods = _periods(headers)
    _close_periods(headers, periods[:5])

    refused = client.post(f"{YEAR}/close", headers=headers)
    assert refused.status_code == 409
    assert "2026-06" in refused.json()["detail"]
    assert "2026-05" not in refused.json()["detail"]

    # The last period open is refused too: the close never closes periods.
    _close_periods(headers, periods[5:-1])
    last_open = client.post(f"{YEAR}/close", headers=headers)
    assert last_open.status_code == 409
    assert last_open.json()["detail"].endswith("still open: 2026-12")
    assert client.get(YEAR, headers=headers).json()["closed_period_count"] == 11

    _close_periods(headers, periods[-1:])
    closed = client.post(f"{YEAR}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    assert closed.json()["closing_journal_id"] is not None


def test_year_end_close_posts_a_loss_as_a_debit_to_retained_earnings() -> None:
    org_id, account_id, headers = _admin()
    _post(org_id, account_id, date(2026, 2, 1), ("cash", 100_000_00, 0), ("revenue", 0, 100_000_00))
    _post(
        org_id,
        account_id,
        date(2026, 2, 2),
        ("contractor_expense", 250_000_00, 0),
        ("cash", 0, 250_000_00),
    )
    _close_periods(headers, _periods(headers))
    before = _balance_sheet(headers)

    closed = client.post(f"{YEAR}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    assert closed.json()["profit_minor"] == -150_000_00
    sheet = _balance_sheet(headers)
    assert sheet["balanced"] is True
    assert sheet["profit_and_loss_reserve_minor"] == 0
    assert _equity(sheet)["retained_earnings"] == -150_000_00
    assert sheet["total_equity_minor"] == before["total_equity_minor"]


def test_year_end_close_needs_periods_retained_earnings_and_balances() -> None:
    _org_id, _account_id, headers = _admin(retained_earnings=False)
    no_periods = client.post(f"{YEAR}/close", headers=headers)
    assert no_periods.status_code == 404
    assert client.get(YEAR, headers=headers).status_code == 404
    assert (
        client.post(f"{YEAR}/reopen", headers=headers, json={"reason": "Nothing here"}).status_code
        == 404
    )

    periods = _periods(headers)
    _close_periods(headers, periods)
    no_account = client.post(f"{YEAR}/close", headers=headers)
    assert no_account.status_code == 409
    assert "retained earnings" in no_account.json()["detail"]

    created = client.post(
        "/api/v1/chart-of-accounts",
        headers=headers,
        json={"name": "Retained Earnings", "type": "equity", "code": "retained_earnings"},
    )
    assert created.status_code == 201, created.text
    nothing = client.post(f"{YEAR}/close", headers=headers)
    assert nothing.status_code == 409
    assert "no revenue or expense balances" in nothing.json()["detail"]
    assert client.get(YEAR, headers=headers).json()["closed"] is False


def test_year_end_close_uses_the_retained_earnings_mapping() -> None:
    org_id, account_id, headers = _admin(retained_earnings=False)
    reserve = client.post(
        "/api/v1/chart-of-accounts",
        headers=headers,
        json={"name": "Accumulated Profits", "type": "equity", "code": "accumulated_profits"},
    )
    assert reserve.status_code == 201, reserve.text
    mapped = client.put(
        "/api/v1/posting-account-mappings/RETAINED_EARNINGS",
        headers=headers,
        json={"chart_account_id": reserve.json()["id"]},
    )
    assert mapped.status_code == 200, mapped.text
    _year_of_trading(org_id, account_id)
    _close_periods(headers, _periods(headers))

    closed = client.post(f"{YEAR}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    assert _equity(_balance_sheet(headers))["accumulated_profits"] == 600_000_00


def test_year_end_close_respects_the_lock_date() -> None:
    # A past year: a lock date can't be in the future.
    year = "/api/v1/accounting-periods/fiscal-years/2025"
    org_id, account_id, headers = _admin()
    _post(org_id, account_id, date(2025, 5, 5), ("cash", 70_000_00, 0), ("revenue", 0, 70_000_00))
    _close_periods(headers, _periods(headers, 2025))
    closed_periods = _period_states(headers, 2025)
    locked = client.patch(
        "/api/v1/accounting-settings", headers=headers, json={"lock_date": "2025-12-31"}
    )
    assert locked.status_code == 200, locked.text

    refused = client.post(f"{year}/close", headers=headers)
    assert refused.status_code == 409
    assert "locked" in refused.json()["detail"]
    # Nothing posted, and December is still closed.
    assert _period_states(headers, 2025) == closed_periods
    assert client.get(year, headers=headers).json()["closed"] is False

    unlocked = client.patch(
        "/api/v1/accounting-settings", headers=headers, json={"lock_date": None}
    )
    assert unlocked.status_code == 200, unlocked.text
    closed = client.post(f"{year}/close", headers=headers)
    assert closed.status_code == 200, closed.text
    assert closed.json()["profit_minor"] == 70_000_00

    # Locking after the close protects it from a reopen as well.
    relocked = client.patch(
        "/api/v1/accounting-settings", headers=headers, json={"lock_date": "2025-12-31"}
    )
    assert relocked.status_code == 200, relocked.text
    reopen = client.post(f"{year}/reopen", headers=headers, json={"reason": "Late adjustment"})
    assert reopen.status_code == 409
    assert "locked" in reopen.json()["detail"]
    assert client.get(year, headers=headers).json()["closed"] is True


def test_year_end_close_role_checks_match_the_period_endpoints() -> None:
    org_id, account_id, headers = _admin()
    _year_of_trading(org_id, account_id)
    _close_periods(headers, _periods(headers))

    accountant = _member(org_id, Role.ACCOUNTANT)
    for role in (Role.PAYROLL_MANAGER, Role.AUDITOR):
        viewer = _member(org_id, role)
        assert client.get(YEAR, headers=viewer).status_code == 200
        assert client.post(f"{YEAR}/close", headers=viewer).status_code == 403
        assert (
            client.post(
                f"{YEAR}/reopen", headers=viewer, json={"reason": "Not allowed to"}
            ).status_code
            == 403
        )

    assert client.post(f"{YEAR}/close", headers=accountant).status_code == 200
    short = client.post(f"{YEAR}/reopen", headers=accountant, json={"reason": "no"})
    assert short.status_code == 422
    reopened = client.post(f"{YEAR}/reopen", headers=accountant, json={"reason": "Adjustment"})
    assert reopened.status_code == 200, reopened.text


def test_budget_actuals_ignore_the_closing_journal() -> None:
    org_id, account_id, headers = _admin()
    _year_of_trading(org_id, account_id)
    budget = client.post(
        "/api/v1/budgets",
        headers=headers,
        json={
            "name": "FY2026",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "lines": [{"account_code": "contractor_expense", "amount_minor": 500_000_00}],
        },
    )
    assert budget.status_code == 201, budget.text
    actuals_url = f"/api/v1/budgets/{budget.json()['id']}/actuals"
    # The year's expense counts by its accounting date, whenever it was entered.
    before = client.get(actuals_url, headers=headers)
    assert before.status_code == 200, before.text
    assert before.json()["lines"][0]["actual_minor"] == 400_000_00

    _close_periods(headers, _periods(headers))
    closed = client.post(f"{YEAR}/close", headers=headers)
    assert closed.status_code == 200, closed.text

    # The closing journal, dated 31 December inside the budget period,
    # credits the expense to zero; actuals leave it out.
    actuals = client.get(actuals_url, headers=headers)
    assert actuals.status_code == 200, actuals.text
    assert actuals.json()["lines"][0]["actual_minor"] == 400_000_00
