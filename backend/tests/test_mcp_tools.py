import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.db.models import (
    Balance,
    CategorySource,
    Consent,
    ConsentStatus,
    MatchType,
    Rule,
    RuleField,
    RuleSource,
    RuleStatus,
    SyncRun,
    SyncStatus,
    Transaction,
)
from finsync.mcp.server import build_server
from tests.fakes import FixedClock
from tests.mcp_client import call, outcome, server_instructions, text, tool_hints, tool_names
from tests.query_data import add_account, add_tx, set_budget

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
CREATED = datetime(2026, 11, 1, tzinfo=UTC)
FOOD = 1
RESTAURANTS = 2
FUEL = 4
BILLS = 6
OWN_TRANSFERS = 12
INCOME = 13
ACCOUNT_NUMBER = "61109010140000071219812874"
CARD_NUMBER = "4111 1111 1111 1111"
SENSITIVE = re.compile(r"\d{26}|\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}")

Seed = Callable[[Session], None]


@pytest.fixture
def server(engine: Engine) -> MCPServer:
    return build_server(engine, FixedClock(NOW))


def seed(engine: Engine, fill: Seed) -> None:
    with Session(engine) as session:
        fill(session)
        session.commit()


def add_rule(
    session: Session,
    pattern: str,
    category_id: int,
    status: RuleStatus,
    field: RuleField = RuleField.COUNTERPARTY,
) -> None:
    session.add(
        Rule(
            pattern=pattern,
            field=field,
            match_type=MatchType.CONTAINS,
            category_id=category_id,
            priority=0,
            source=RuleSource.LEARNED,
            status=status,
            created_at=CREATED,
        )
    )
    session.flush()


def tx_states(engine: Engine) -> list[tuple[int | None, int | None, CategorySource | None]]:
    with Session(engine) as session:
        transactions = session.exec(select(Transaction).order_by(col(Transaction.id))).all()
        return [(tx.id, tx.category_id, tx.category_source) for tx in transactions]


def rule_statuses(engine: Engine) -> list[tuple[int | None, str, RuleStatus]]:
    with Session(engine) as session:
        rules = session.exec(select(Rule).order_by(col(Rule.id))).all()
        return [(rule.id, rule.pattern, rule.status) for rule in rules]


def month_data(session: Session) -> None:
    pln = add_account(session, "Main", "PLN")
    eur = add_account(session, "Euro", "EUR")
    add_tx(session, pln, date(2026, 11, 10), 850000, category_id=INCOME)
    add_tx(session, pln, date(2026, 11, 11), -2000, category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 12), -3000, category_id=RESTAURANTS)
    add_tx(session, pln, date(2026, 11, 13), -5000, category_id=OWN_TRANSFERS, internal=True)
    add_tx(session, pln, date(2026, 11, 14), -700)
    add_tx(session, eur, date(2026, 11, 15), -1250, currency="EUR", category_id=FUEL)
    add_tx(session, pln, date(2026, 10, 31), -9000, category_id=FOOD)


def comparison_data(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 10, 2), -25000, category_id=FOOD)
    add_tx(session, account, date(2026, 10, 20), -15000, category_id=FOOD)
    add_tx(session, account, date(2026, 10, 5), -12000, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 1), -30000, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 30), -15550, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 7), -8000, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 10), 850000, category_id=INCOME)
    add_tx(session, account, date(2026, 11, 11), -70000, category_id=OWN_TRANSFERS, internal=True)


def sensitive_data(session: Session) -> None:
    account = add_account(session)
    add_tx(
        session,
        account,
        date(2026, 11, 3),
        -4599,
        description=f"Payment {ACCOUNT_NUMBER} card {CARD_NUMBER}",
        counterparty=f"PL{ACCOUNT_NUMBER}",
    )
    add_rule(session, ACCOUNT_NUMBER, BILLS, RuleStatus.PROPOSED)
    session.add(
        SyncRun(
            account_id=account,
            started_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
            status=SyncStatus.FAILED,
            error=f"Account {ACCOUNT_NUMBER} failed",
        )
    )


def test_tools_declare_whether_they_change_data(server: MCPServer) -> None:
    result = tool_hints(server)

    assert result == {
        "compare_months": (True, False),
        "get_balances": (True, False),
        "get_budget_status": (True, False),
        "get_spending_by_category": (True, False),
        "get_summary": (True, False),
        "get_sync_status": (True, False),
        "get_transactions": (True, False),
        "get_uncategorized": (True, False),
        "list_categories": (True, False),
        "list_proposed_rules": (True, False),
        "review_rule": (False, False),
        "set_category": (False, False),
    }


def test_server_offers_all_finsync_tools(server: MCPServer) -> None:
    result = tool_names(server)

    assert (server.name, result) == (
        "finsync",
        [
            "compare_months",
            "get_balances",
            "get_budget_status",
            "get_spending_by_category",
            "get_summary",
            "get_sync_status",
            "get_transactions",
            "get_uncategorized",
            "list_categories",
            "list_proposed_rules",
            "review_rule",
            "set_category",
        ],
    )


def test_server_tells_claude_how_to_read_results(server: MCPServer) -> None:
    result = server_instructions(server)

    assert result == (
        "Personal finance data from the user's bank accounts. Amounts are strings with two "
        "decimal places and a currency code; totals are kept apart per currency. Months use "
        "YYYY-MM and dates use YYYY-MM-DD in the Europe/Warsaw time zone. Categories are "
        "referenced by id; call list_categories to see them."
    )


def test_get_summary_gives_totals_per_currency_and_top_categories(
    engine: Engine, server: MCPServer
) -> None:
    seed(engine, month_data)

    result = call(server, "get_summary", {"month": "2026-11"})

    assert outcome(result) == (
        False,
        {
            "month": "2026-11",
            "totals": [
                {
                    "currency": "EUR",
                    "income": "0.00 EUR",
                    "expenses": "12.50 EUR",
                    "net": "-12.50 EUR",
                },
                {
                    "currency": "PLN",
                    "income": "8500.00 PLN",
                    "expenses": "57.00 PLN",
                    "net": "8443.00 PLN",
                },
            ],
            "top_categories": [
                {"category_id": FUEL, "category": "Paliwo", "spent": "12.50 EUR"},
                {"category_id": RESTAURANTS, "category": "Restauracje", "spent": "30.00 PLN"},
                {"category_id": FOOD, "category": "Jedzenie", "spent": "20.00 PLN"},
                {"category_id": None, "category": None, "spent": "7.00 PLN"},
            ],
        },
    )


def test_get_summary_reports_invalid_month(server: MCPServer) -> None:
    result = call(server, "get_summary", {"month": "2026-13"})

    assert outcome(result) == (
        True,
        "Error executing tool get_summary: Month must be in YYYY-MM format, got '2026-13'.",
    )


def test_get_spending_by_category_lists_spending_in_range(
    engine: Engine, server: MCPServer
) -> None:
    seed(engine, month_data)

    result = call(
        server, "get_spending_by_category", {"date_from": "2026-11-11", "date_to": "2026-11-14"}
    )

    assert outcome(result) == (
        False,
        {
            "date_from": "2026-11-11",
            "date_to": "2026-11-14",
            "categories": [
                {"category_id": RESTAURANTS, "category": "Restauracje", "spent": "30.00 PLN"},
                {"category_id": FOOD, "category": "Jedzenie", "spent": "20.00 PLN"},
                {"category_id": None, "category": None, "spent": "7.00 PLN"},
            ],
        },
    )


def test_get_spending_by_category_reports_reversed_range(server: MCPServer) -> None:
    result = call(
        server, "get_spending_by_category", {"date_from": "2026-11-02", "date_to": "2026-11-01"}
    )

    assert outcome(result) == (
        True,
        "Error executing tool get_spending_by_category: "
        "Start date 2026-11-02 is after end date 2026-11-01.",
    )


def test_get_spending_by_category_rejects_malformed_date(server: MCPServer) -> None:
    result = call(
        server, "get_spending_by_category", {"date_from": "2026-13-01", "date_to": "2026-11-01"}
    )

    assert result.is_error is True


def test_compare_months_gives_expected_amounts(engine: Engine, server: MCPServer) -> None:
    seed(engine, comparison_data)

    result = call(server, "compare_months", {"month_a": "2026-10", "month_b": "2026-11"})

    assert outcome(result) == (
        False,
        {
            "month_a": "2026-10",
            "month_b": "2026-11",
            "categories": [
                {
                    "category_id": FOOD,
                    "category": "Jedzenie",
                    "spent_a": "400.00 PLN",
                    "spent_b": "455.50 PLN",
                    "change": "55.50 PLN",
                },
                {
                    "category_id": RESTAURANTS,
                    "category": "Restauracje",
                    "spent_a": "120.00 PLN",
                    "spent_b": "80.00 PLN",
                    "change": "-40.00 PLN",
                },
            ],
        },
    )


def test_compare_months_reports_invalid_month(server: MCPServer) -> None:
    result = call(server, "compare_months", {"month_a": "2026-10", "month_b": "11"})

    assert outcome(result) == (
        True,
        "Error executing tool compare_months: Month must be in YYYY-MM format, got '11'.",
    )


def test_get_transactions_returns_anonymized_transactions(
    engine: Engine, server: MCPServer
) -> None:
    def fill(session: Session) -> None:
        sensitive_data(session)
        add_tx(
            session,
            1,
            date(2026, 11, 4),
            -10000,
            category_id=OWN_TRANSFERS,
            description="Own transfer",
            internal=True,
        )

    seed(engine, fill)

    result = call(server, "get_transactions", {"date_from": "2026-11-01", "date_to": "2026-11-30"})

    assert outcome(result) == (
        False,
        {
            "transactions": [
                {
                    "id": 2,
                    "date": "2026-11-04",
                    "amount": "-100.00 PLN",
                    "description": "Own transfer",
                    "counterparty": None,
                    "category_id": OWN_TRANSFERS,
                    "category": "Przelewy własne",
                    "internal_transfer": True,
                },
                {
                    "id": 1,
                    "date": "2026-11-03",
                    "amount": "-45.99 PLN",
                    "description": "Payment [ACCOUNT] card [CARD]",
                    "counterparty": "[IBAN]",
                    "category_id": None,
                    "category": None,
                    "internal_transfer": False,
                },
            ]
        },
    )


def test_get_transactions_passes_filters_and_limit(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD, description="Lidl 1")
        add_tx(session, account, date(2026, 11, 4), -200, category_id=FOOD, description="Lidl 2")
        add_tx(session, account, date(2026, 11, 5), -300, category_id=FOOD, description="Aldi")
        add_tx(session, account, date(2026, 11, 6), -400, description="Lidl 3")

    seed(engine, fill)

    result = call(
        server,
        "get_transactions",
        {
            "date_from": "2026-11-01",
            "date_to": "2026-11-30",
            "category": FOOD,
            "query": "lidl",
            "limit": 1,
        },
    )

    assert [item["id"] for item in outcome(result)[1].get("transactions", [])] == [2]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"limit": 501},
            "Error executing tool get_transactions: Limit must be between 1 and 500, got 501.",
        ),
        (
            {"limit": 0},
            "Error executing tool get_transactions: Limit must be between 1 and 500, got 0.",
        ),
        ({"category": 99}, "Error executing tool get_transactions: Unknown category id 99."),
    ],
)
def test_get_transactions_reports_invalid_arguments(
    server: MCPServer, arguments: dict[str, Any], message: str
) -> None:
    result = call(
        server,
        "get_transactions",
        {"date_from": "2026-11-01", "date_to": "2026-11-30", **arguments},
    )

    assert outcome(result) == (True, message)


def test_get_uncategorized_returns_anonymized_transactions_without_category(
    engine: Engine, server: MCPServer
) -> None:
    def fill(session: Session) -> None:
        sensitive_data(session)
        add_tx(session, 1, date(2026, 11, 4), -200, category_id=FOOD)
        add_tx(session, 1, date(2026, 11, 5), -300, internal=True)

    seed(engine, fill)

    result = call(server, "get_uncategorized", {"limit": 10})

    assert outcome(result) == (
        False,
        {
            "transactions": [
                {
                    "id": 1,
                    "date": "2026-11-03",
                    "amount": "-45.99 PLN",
                    "description": "Payment [ACCOUNT] card [CARD]",
                    "counterparty": "[IBAN]",
                    "category_id": None,
                    "category": None,
                    "internal_transfer": False,
                }
            ]
        },
    )


def test_get_uncategorized_reports_invalid_limit(server: MCPServer) -> None:
    result = call(server, "get_uncategorized", {"limit": 501})

    assert outcome(result) == (
        True,
        "Error executing tool get_uncategorized: Limit must be between 1 and 500, got 501.",
    )


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_transactions", {"date_from": "2026-11-01", "date_to": "2026-11-30"}),
        ("get_uncategorized", {}),
        ("list_proposed_rules", {}),
        ("get_sync_status", {}),
    ],
)
def test_tool_results_contain_no_account_or_card_numbers(
    engine: Engine, server: MCPServer, name: str, arguments: dict[str, Any]
) -> None:
    seed(engine, sensitive_data)

    result = call(server, name, arguments)

    assert (result.is_error, SENSITIVE.findall(text(result)), "[ACCOUNT]" in text(result)) == (
        False,
        [],
        True,
    )


def test_set_category_saves_manual_category_and_rule(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        add_tx(session, account, date(2026, 11, 3), -100, counterparty="Żabka Polska")
        add_tx(session, account, date(2026, 11, 4), -200, counterparty="ŻABKA POLSKA")

    seed(engine, fill)

    result = call(
        server, "set_category", {"transaction_id": 1, "category": FOOD, "create_rule": True}
    )

    assert (outcome(result), tx_states(engine), rule_statuses(engine)) == (
        (False, {"transaction_id": 1, "category_id": FOOD, "rule_id": 1, "updated": 1}),
        [(1, FOOD, CategorySource.MANUAL), (2, FOOD, CategorySource.RULE_MANUAL)],
        [(1, "Żabka Polska", RuleStatus.ACTIVE)],
    )


def test_set_category_without_rule_by_default(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        add_tx(session, account, date(2026, 11, 3), -100, counterparty="Shop")

    seed(engine, fill)

    result = call(server, "set_category", {"transaction_id": 1, "category": FOOD})

    assert (outcome(result), tx_states(engine), rule_statuses(engine)) == (
        (False, {"transaction_id": 1, "category_id": FOOD, "rule_id": None, "updated": 0}),
        [(1, FOOD, CategorySource.MANUAL)],
        [],
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"transaction_id": 99, "category": FOOD},
            "Error executing tool set_category: Transaction 99 not found.",
        ),
        (
            {"transaction_id": 1, "category": 99},
            "Error executing tool set_category: Unknown category id 99.",
        ),
        (
            {"transaction_id": 1, "category": FOOD, "create_rule": True},
            "Error executing tool set_category: Pattern must not be empty.",
        ),
    ],
)
def test_set_category_reports_errors_without_changes(
    engine: Engine, server: MCPServer, arguments: dict[str, Any], message: str
) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        add_tx(session, account, date(2026, 11, 3), -100, description=" ")

    seed(engine, fill)

    result = call(server, "set_category", arguments)

    assert (outcome(result), tx_states(engine), rule_statuses(engine)) == (
        (True, message),
        [(1, None, None)],
        [],
    )


def test_list_categories_gives_ids_and_names(server: MCPServer) -> None:
    result = call(server, "list_categories")

    assert outcome(result) == (
        False,
        {
            "categories": [
                {"id": 1, "name": "Jedzenie"},
                {"id": 2, "name": "Restauracje"},
                {"id": 3, "name": "Transport"},
                {"id": 4, "name": "Paliwo"},
                {"id": 5, "name": "Mieszkanie"},
                {"id": 6, "name": "Rachunki"},
                {"id": 7, "name": "Subskrypcje"},
                {"id": 8, "name": "Zdrowie"},
                {"id": 9, "name": "Zakupy"},
                {"id": 10, "name": "Rozrywka"},
                {"id": 11, "name": "Zwierzęta"},
                {"id": 12, "name": "Przelewy własne"},
                {"id": 13, "name": "Przychody"},
                {"id": 14, "name": "Inne"},
            ]
        },
    )


def test_list_proposed_rules_lists_only_proposed_rules(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        add_rule(session, "orlen", FUEL, RuleStatus.ACTIVE)
        add_rule(session, "pge", BILLS, RuleStatus.PROPOSED)
        add_rule(session, "uber", RESTAURANTS, RuleStatus.REJECTED)
        add_rule(session, "Netflix", BILLS, RuleStatus.PROPOSED, field=RuleField.DESCRIPTION)

    seed(engine, fill)

    result = call(server, "list_proposed_rules")

    assert outcome(result) == (
        False,
        {
            "rules": [
                {
                    "id": 2,
                    "pattern": "pge",
                    "field": "counterparty",
                    "match_type": "contains",
                    "category_id": BILLS,
                    "category": "Rachunki",
                },
                {
                    "id": 4,
                    "pattern": "Netflix",
                    "field": "description",
                    "match_type": "contains",
                    "category_id": BILLS,
                    "category": "Rachunki",
                },
            ]
        },
    )


def test_list_proposed_rules_anonymizes_patterns(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        add_rule(session, f"PL{ACCOUNT_NUMBER}", BILLS, RuleStatus.PROPOSED)

    seed(engine, fill)

    result = call(server, "list_proposed_rules")

    assert [rule["pattern"] for rule in outcome(result)[1].get("rules", [])] == ["[IBAN]"]


def test_review_rule_approves_and_applies_rule(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        add_rule(session, "orlen", FUEL, RuleStatus.PROPOSED)
        add_tx(session, account, date(2026, 11, 3), -100, counterparty="ORLEN S.A.")

    seed(engine, fill)

    result = call(server, "review_rule", {"rule_id": 1, "approve": True})

    assert (outcome(result), rule_statuses(engine), tx_states(engine)) == (
        (False, {"rule_id": 1, "status": "active", "updated": 1}),
        [(1, "orlen", RuleStatus.ACTIVE)],
        [(1, FUEL, CategorySource.RULE_LEARNED)],
    )


def test_review_rule_rejects_rule(engine: Engine, server: MCPServer) -> None:
    seed(engine, lambda session: add_rule(session, "orlen", FUEL, RuleStatus.PROPOSED))

    result = call(server, "review_rule", {"rule_id": 1, "approve": False})

    assert (outcome(result), rule_statuses(engine)) == (
        (False, {"rule_id": 1, "status": "rejected", "updated": 0}),
        [(1, "orlen", RuleStatus.REJECTED)],
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"rule_id": 99, "approve": True}, "Error executing tool review_rule: Rule 99 not found."),
        (
            {"rule_id": 1, "approve": True},
            "Error executing tool review_rule: Rule 1 is active, not proposed.",
        ),
    ],
)
def test_review_rule_reports_errors(
    engine: Engine, server: MCPServer, arguments: dict[str, Any], message: str
) -> None:
    seed(engine, lambda session: add_rule(session, "orlen", FUEL, RuleStatus.ACTIVE))

    result = call(server, "review_rule", arguments)

    assert outcome(result) == (True, message)


def test_get_budget_status_compares_spending_with_budgets(
    engine: Engine, server: MCPServer
) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        set_budget(session, FOOD, 100000)
        set_budget(session, RESTAURANTS, 10000)
        add_tx(session, account, date(2026, 11, 3), -75000, category_id=FOOD)
        add_tx(session, account, date(2026, 11, 4), -12550, category_id=RESTAURANTS)

    seed(engine, fill)

    result = call(server, "get_budget_status", {"month": "2026-11"})

    assert outcome(result) == (
        False,
        {
            "month": "2026-11",
            "categories": [
                {
                    "category_id": FOOD,
                    "category": "Jedzenie",
                    "budget": "1000.00 PLN",
                    "spent": "750.00 PLN",
                    "remaining": "250.00 PLN",
                },
                {
                    "category_id": RESTAURANTS,
                    "category": "Restauracje",
                    "budget": "100.00 PLN",
                    "spent": "125.50 PLN",
                    "remaining": "-25.50 PLN",
                },
            ],
        },
    )


def test_get_budget_status_reports_invalid_month(server: MCPServer) -> None:
    result = call(server, "get_budget_status", {"month": "november"})

    assert outcome(result) == (
        True,
        "Error executing tool get_budget_status: Month must be in YYYY-MM format, got 'november'.",
    )


def test_get_sync_status_of_empty_database(server: MCPServer) -> None:
    result = call(server, "get_sync_status")

    assert outcome(result) == (False, {"last_sync": None, "consent": None, "accesses": []})


def test_get_sync_status_reports_local_times(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        session.add(
            Consent(
                provider="enable_banking",
                session_id="session-1",
                aspsp_name="Bank",
                valid_until=datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
                status=ConsentStatus.ACTIVE,
                created_at=datetime(2026, 9, 14, 12, 0, tzinfo=UTC),
            )
        )
        session.add(
            SyncRun(
                account_id=account,
                started_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
                finished_at=datetime(2026, 12, 3, 10, 1, tzinfo=UTC),
                status=SyncStatus.SUCCESS,
                fetched=12,
                inserted=4,
                api_calls=2,
            )
        )

    seed(engine, fill)

    result = call(server, "get_sync_status")

    assert outcome(result) == (
        False,
        {
            "last_sync": {
                "started_at": "2026-12-03T11:00:00+01:00",
                "finished_at": "2026-12-03T11:01:00+01:00",
                "status": "success",
                "fetched": 12,
                "inserted": 4,
                "error": None,
            },
            "consent": {
                "bank": "Bank",
                "valid_until": "2026-12-13T13:00:00+01:00",
                "days_left": 10,
                "expired": False,
                "expiring_soon": False,
            },
            "accesses": [{"account_id": 1, "name": "Main", "used": 1, "remaining": 3}],
        },
    )


@pytest.fixture
def utc_system_time_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("utc_system_time_zone")
def test_get_sync_status_uses_warsaw_time_on_utc_system(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        account = add_account(session)
        session.add(
            SyncRun(
                account_id=account,
                started_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
                status=SyncStatus.SUCCESS,
            )
        )

    seed(engine, fill)

    result = call(server, "get_sync_status")

    assert outcome(result)[1]["last_sync"]["started_at"] == "2026-12-03T11:00:00+01:00"


def test_get_balances_of_empty_database(server: MCPServer) -> None:
    result = call(server, "get_balances")

    assert outcome(result) == (False, {"accounts": [], "totals": []})


def test_get_balances_formats_amounts_and_dates(engine: Engine, server: MCPServer) -> None:
    def fill(session: Session) -> None:
        main = add_account(session, "Main")
        add_account(session, "New")
        euro = add_account(session, "Euro", currency="EUR")
        for account, amount, currency in ((main, 123456, "PLN"), (euro, -2005, "EUR")):
            session.add(
                Balance(
                    account_id=account,
                    amount_minor=amount,
                    currency=currency,
                    as_of=date(2026, 12, 2),
                    created_at=CREATED,
                )
            )

    seed(engine, fill)

    result = call(server, "get_balances")

    assert outcome(result) == (
        False,
        {
            "accounts": [
                {"account_id": 1, "name": "Main", "balance": "1234.56 PLN", "as_of": "2026-12-02"},
                {"account_id": 2, "name": "New", "balance": None, "as_of": None},
                {"account_id": 3, "name": "Euro", "balance": "-20.05 EUR", "as_of": "2026-12-02"},
            ],
            "totals": [
                {"currency": "EUR", "balance": "-20.05 EUR"},
                {"currency": "PLN", "balance": "1234.56 PLN"},
            ],
        },
    )
