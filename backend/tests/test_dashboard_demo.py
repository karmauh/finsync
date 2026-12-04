import json
import re
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from typer.testing import CliRunner

from finsync.cli import build_app
from finsync.config import Settings
from finsync.dashboard_demo import build_demo_database, demo_requests, demo_snapshot
from tests.fakes import FixedClock, InMemorySecretStore

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
SENSITIVE = re.compile(r"\d{26}|\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}")
MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
RANGES = [
    {"date_from": "2026-07-01", "date_to": "2026-07-31"},
    {"date_from": "2026-08-01", "date_to": "2026-08-31"},
    {"date_from": "2026-09-01", "date_to": "2026-09-30"},
    {"date_from": "2026-10-01", "date_to": "2026-10-31"},
    {"date_from": "2026-11-01", "date_to": "2026-11-30"},
    {"date_from": "2026-12-01", "date_to": "2026-12-31"},
]
DECEMBER_REQUESTS: list[tuple[str, dict[str, Any]]] = [
    ("get_summary", {"month": "2026-07"}),
    ("get_summary", {"month": "2026-08"}),
    ("get_summary", {"month": "2026-09"}),
    ("get_summary", {"month": "2026-10"}),
    ("get_summary", {"month": "2026-11"}),
    ("get_summary", {"month": "2026-12"}),
    ("get_spending_by_category", RANGES[0]),
    ("get_spending_by_category", RANGES[1]),
    ("get_spending_by_category", RANGES[2]),
    ("get_spending_by_category", RANGES[3]),
    ("get_spending_by_category", RANGES[4]),
    ("get_spending_by_category", RANGES[5]),
    ("get_budget_status", {"month": "2026-07"}),
    ("get_budget_status", {"month": "2026-08"}),
    ("get_budget_status", {"month": "2026-09"}),
    ("get_budget_status", {"month": "2026-10"}),
    ("get_budget_status", {"month": "2026-11"}),
    ("get_budget_status", {"month": "2026-12"}),
    ("get_transactions", {**RANGES[0], "limit": 500}),
    ("get_transactions", {**RANGES[1], "limit": 500}),
    ("get_transactions", {**RANGES[2], "limit": 500}),
    ("get_transactions", {**RANGES[3], "limit": 500}),
    ("get_transactions", {**RANGES[4], "limit": 500}),
    ("get_transactions", {**RANGES[5], "limit": 500}),
    ("compare_months", {"month_a": "2026-07", "month_b": "2026-08"}),
    ("compare_months", {"month_a": "2026-08", "month_b": "2026-09"}),
    ("compare_months", {"month_a": "2026-09", "month_b": "2026-10"}),
    ("compare_months", {"month_a": "2026-10", "month_b": "2026-11"}),
    ("compare_months", {"month_a": "2026-11", "month_b": "2026-12"}),
    ("get_uncategorized", {"limit": 500}),
    ("list_categories", {}),
    ("list_proposed_rules", {}),
    ("get_sync_status", {}),
    ("get_balances", {}),
]


def results(snapshot: dict[str, Any], tool: str) -> list[Any]:
    return [call["result"] for call in snapshot.get("calls", []) if call["tool"] == tool]


def last_result(snapshot: dict[str, Any], tool: str) -> dict[str, Any]:
    found = results(snapshot, tool)
    return found[-1] if found else {}


def read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def test_demo_requests_cover_six_months_up_to_today() -> None:
    result = demo_requests(date(2026, 12, 3))

    assert result == DECEMBER_REQUESTS


def test_demo_requests_cross_year_boundary() -> None:
    result = demo_requests(date(2026, 2, 15))

    assert [request["month"] for tool, request in result if tool == "get_summary"] == [
        "2025-09",
        "2025-10",
        "2025-11",
        "2025-12",
        "2026-01",
        "2026-02",
    ]


def test_demo_snapshot_records_every_request_with_its_result(engine: Engine) -> None:
    clock = FixedClock(NOW)
    build_demo_database(engine, clock)

    result = demo_snapshot(engine, clock)

    assert (
        result.get("generated_at"),
        [(call["tool"], call["input"]) for call in result.get("calls", [])],
    ) == ("2026-12-03T13:00:00+01:00", DECEMBER_REQUESTS)


@pytest.fixture
def utc_system_time_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("utc_system_time_zone")
def test_demo_snapshot_uses_warsaw_time_on_utc_system(engine: Engine) -> None:
    clock = FixedClock(NOW)
    build_demo_database(engine, clock)

    result = demo_snapshot(engine, clock)

    assert result.get("generated_at") == "2026-12-03T13:00:00+01:00"


def test_demo_snapshot_has_budgets_rules_and_consent(engine: Engine) -> None:
    clock = FixedClock(NOW)
    build_demo_database(engine, clock)

    result = demo_snapshot(engine, clock)

    budgets = last_result(result, "get_budget_status").get("categories", [])
    rules = last_result(result, "list_proposed_rules").get("rules", [])
    sync = last_result(result, "get_sync_status")
    assert (
        [(item["category"], item["budget"]) for item in budgets],
        [(rule["pattern"], rule["field"], rule["category"]) for rule in rules],
        sync.get("consent"),
        sync.get("accesses"),
    ) == (
        [
            ("Jedzenie", "1200.00 PLN"),
            ("Restauracje", "400.00 PLN"),
            ("Transport", "250.00 PLN"),
            ("Rozrywka", "200.00 PLN"),
        ],
        [
            ("Pizzeria Demo", "counterparty", "Restauracje"),
            ("Spółdzielnia Mieszkaniowa Przykład", "counterparty", "Mieszkanie"),
            ("ACME Sp. z o.o.", "counterparty", "Przychody"),
        ],
        {
            "bank": "Demo Bank",
            "valid_until": "2027-02-01T13:00:00+01:00",
            "days_left": 60,
            "expired": False,
            "expiring_soon": False,
        },
        [
            {"account_id": 1, "name": "Konto osobiste", "used": 0, "remaining": 4},
            {"account_id": 2, "name": "Konto walutowe EUR", "used": 0, "remaining": 4},
        ],
    )


def test_demo_snapshot_has_balance_of_each_account_as_of_today(engine: Engine) -> None:
    clock = FixedClock(NOW)
    build_demo_database(engine, clock)

    result = demo_snapshot(engine, clock)

    balances = last_result(result, "get_balances")
    assert (
        [
            (item["name"], item["as_of"], item["balance"].split()[-1])
            for item in balances.get("accounts", [])
        ],
        [total["currency"] for total in balances.get("totals", [])],
    ) == (
        [("Konto osobiste", "2026-12-03", "PLN"), ("Konto walutowe EUR", "2026-12-03", "EUR")],
        ["EUR", "PLN"],
    )


def test_demo_snapshot_has_pln_totals_for_every_month(engine: Engine) -> None:
    clock = FixedClock(NOW)
    build_demo_database(engine, clock)

    result = demo_snapshot(engine, clock)

    assert [
        [total["currency"] for total in summary["totals"] if total["currency"] == "PLN"]
        for summary in results(result, "get_summary")
    ] == [["PLN"]] * 6


def test_demo_snapshot_contains_no_account_or_card_numbers(engine: Engine) -> None:
    clock = FixedClock(NOW)
    build_demo_database(engine, clock)

    result = demo_snapshot(engine, clock)

    assert (len(result.get("calls", [])), SENSITIVE.findall(json.dumps(result))) == (34, [])


def test_dashboard_demo_command_writes_snapshot_without_touching_database(
    tmp_path: Path, db_path: Path
) -> None:
    settings = Settings(database_path=db_path, demo_mode=True)
    app = build_app(InMemorySecretStore(), settings_factory=lambda: settings, clock=FixedClock(NOW))
    output = tmp_path / "out" / "demo-data.json"

    result = CliRunner().invoke(app, ["dashboard-demo", "--output", str(output)])

    written = read_json(output)
    assert (
        result.exit_code,
        result.stdout,
        [(call["tool"], call["input"]) for call in written.get("calls", [])],
        db_path.exists(),
    ) == (0, f"Demo data: {output} (34 calls)\n", DECEMBER_REQUESTS, False)
