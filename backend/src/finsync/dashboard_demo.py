import asyncio
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import Engine
from sqlmodel import Session, select

from finsync.categorize.seed import default_seed_rules, load_seed_rules
from finsync.categorize.service import apply_rules
from finsync.clock import LOCAL_TIMEZONE, Clock, local_date
from finsync.db.models import (
    Category,
    Consent,
    ConsentStatus,
    MatchType,
    Rule,
    RuleField,
    RuleSource,
    RuleStatus,
)
from finsync.db.session import init_db
from finsync.mcp.server import build_server
from finsync.providers.demo import DemoProvider
from finsync.reports.queries import month_range
from finsync.sync.runner import SyncRunner

DEMO_SALT = "finsync-demo"
TREND_MONTHS = 6
LIST_LIMIT = 500
DEMO_BANK = "Demo Bank"
CONSENT_DAYS_LEFT = 60
CONSENT_AGE = timedelta(days=30)
DEMO_BUDGETS: tuple[tuple[str, int], ...] = (
    ("Jedzenie", 120000),
    ("Restauracje", 40000),
    ("Transport", 25000),
    ("Rozrywka", 20000),
)
DEMO_PROPOSED_RULES: tuple[tuple[str, RuleField, str], ...] = (
    ("Pizzeria Demo", RuleField.COUNTERPARTY, "Restauracje"),
    ("Spółdzielnia Mieszkaniowa Przykład", RuleField.COUNTERPARTY, "Mieszkanie"),
    ("ACME Sp. z o.o.", RuleField.COUNTERPARTY, "Przychody"),
)

ToolRequest = tuple[str, dict[str, Any]]


class DemoSnapshotError(RuntimeError):
    def __init__(self, tool: str) -> None:
        super().__init__(f"Tool {tool} returned no structured result.")


def _months(today: date) -> list[str]:
    index = today.year * 12 + today.month - 1
    return [
        f"{value // 12:04d}-{value % 12 + 1:02d}"
        for value in range(index - TREND_MONTHS + 1, index + 1)
    ]


def demo_requests(today: date) -> list[ToolRequest]:
    months = _months(today)
    ranges = [
        {"date_from": first.isoformat(), "date_to": last.isoformat()}
        for first, last in map(month_range, months)
    ]
    return [
        *[("get_summary", {"month": month}) for month in months],
        *[("get_spending_by_category", dict(span)) for span in ranges],
        *[("get_budget_status", {"month": month}) for month in months],
        *[("get_transactions", {**span, "limit": LIST_LIMIT}) for span in ranges],
        *[
            ("compare_months", {"month_a": first, "month_b": second})
            for first, second in pairwise(months)
        ],
        ("get_uncategorized", {"limit": LIST_LIMIT}),
        ("list_categories", {}),
        ("list_proposed_rules", {}),
        ("get_sync_status", {}),
        ("get_balances", {}),
    ]


def build_demo_database(engine: Engine, clock: Clock) -> None:
    now = clock.now()
    init_db(engine)
    with Session(engine) as session:
        load_seed_rules(session, default_seed_rules(), now)
        session.commit()
    provider = DemoProvider(today=local_date(now))
    SyncRunner(engine, provider, clock, DEMO_SALT).run()
    with Session(engine) as session:
        categories = {category.name: category for category in session.exec(select(Category))}
        for name, budget in DEMO_BUDGETS:
            categories[name].monthly_budget_minor = budget
        ids = {
            name: category_id
            for name, category in categories.items()
            if (category_id := category.id) is not None
        }
        session.add_all(
            Rule(
                pattern=pattern,
                field=field,
                match_type=MatchType.CONTAINS,
                category_id=ids[name],
                source=RuleSource.LEARNED,
                status=RuleStatus.PROPOSED,
                created_at=now,
            )
            for pattern, field, name in DEMO_PROPOSED_RULES
        )
        session.add(
            Consent(
                provider="demo",
                session_id="demo",
                aspsp_name=DEMO_BANK,
                valid_until=now + timedelta(days=CONSENT_DAYS_LEFT),
                status=ConsentStatus.ACTIVE,
                created_at=now - CONSENT_AGE,
            )
        )
        apply_rules(session)
        session.commit()


async def _collect(server: MCPServer, requests: list[ToolRequest]) -> list[dict[str, Any]]:
    calls = []
    for tool, arguments in requests:
        result = await server.call_tool(tool, arguments)
        if not isinstance(result, CallToolResult) or result.structured_content is None:
            raise DemoSnapshotError(tool)
        calls.append({"tool": tool, "input": arguments, "result": result.structured_content})
    return calls


def demo_snapshot(engine: Engine, clock: Clock) -> dict[str, Any]:
    now = clock.now()
    requests = demo_requests(local_date(now))
    return {
        "generated_at": now.astimezone(LOCAL_TIMEZONE).isoformat(),
        "calls": asyncio.run(_collect(build_server(engine, clock), requests)),
    }
