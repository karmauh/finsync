from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.categorize import service
from finsync.categorize.rules import InvalidPatternError
from finsync.clock import LOCAL_TIMEZONE, Clock
from finsync.reports import queries
from finsync.reports.anonymize import anonymize
from finsync.reports.formatting import format_money

READS = ToolAnnotations(read_only_hint=True, destructive_hint=False)
CHANGES = ToolAnnotations(read_only_hint=False, destructive_hint=False)

SERVER_NAME = "finsync"
INSTRUCTIONS = (
    "Personal finance data from the user's bank accounts. Amounts are strings with two decimal "
    "places and a currency code; totals are kept apart per currency. Months use YYYY-MM and "
    "dates use YYYY-MM-DD in the Europe/Warsaw time zone. Categories are referenced by id; "
    "call list_categories to see them."
)
DOMAIN_ERRORS = (
    queries.InvalidMonthError,
    queries.InvalidLimitError,
    queries.InvalidDateRangeError,
    queries.UnknownCategoryError,
    service.TransactionNotFoundError,
    service.RuleNotFoundError,
    service.RuleStatusError,
    InvalidPatternError,
)


def build_server(engine: Engine, clock: Clock) -> MCPServer:
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)

    @contextmanager
    def open_session() -> Iterator[Session]:
        try:
            with Session(engine) as session:
                yield session
        except DOMAIN_ERRORS as error:
            raise ToolError(str(error)) from error

    @server.tool(annotations=READS)
    def get_summary(month: str) -> dict[str, Any]:
        """Income, expenses and net result of a month (YYYY-MM), without transfers between own
        accounts, with the top spending categories."""
        with open_session() as session:
            summary = queries.month_summary(session, month)
        return {
            "month": summary.month,
            "totals": [
                {
                    "currency": total.currency,
                    "income": format_money(total.income_minor, total.currency),
                    "expenses": format_money(-total.expenses_minor, total.currency),
                    "net": format_money(total.net_minor, total.currency),
                }
                for total in summary.totals
            ],
            "top_categories": [_spending(item) for item in summary.top_categories],
        }

    @server.tool(annotations=READS)
    def get_spending_by_category(date_from: date, date_to: date) -> dict[str, Any]:
        """Spending per category between two dates, both inclusive."""
        with open_session() as session:
            spending = queries.spending_by_category(session, date_from, date_to)
        return {
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "categories": [_spending(item) for item in spending],
        }

    @server.tool(annotations=READS)
    def compare_months(month_a: str, month_b: str) -> dict[str, Any]:
        """Spending per category in two months (YYYY-MM) and the change from month_a to
        month_b."""
        with open_session() as session:
            comparison = queries.compare_months(session, month_a, month_b)
        return {
            "month_a": comparison.month_a,
            "month_b": comparison.month_b,
            "categories": [
                {
                    "category_id": item.category_id,
                    "category": item.category,
                    "spent_a": format_money(item.spent_a_minor, item.currency),
                    "spent_b": format_money(item.spent_b_minor, item.currency),
                    "change": format_money(item.change_minor, item.currency),
                }
                for item in comparison.categories
            ],
        }

    @server.tool(annotations=READS)
    def get_transactions(
        date_from: date,
        date_to: date,
        category: int | None = None,
        query: str | None = None,
        limit: int = queries.DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Transactions between two dates, newest first. Optional filters: category id and text
        found in the description or counterparty. Limit 1-500."""
        with open_session() as session:
            views = queries.find_transactions(session, date_from, date_to, category, query, limit)
        return {"transactions": [_transaction(view) for view in views]}

    @server.tool(annotations=READS)
    def get_uncategorized(limit: int = queries.DEFAULT_LIMIT) -> dict[str, Any]:
        """Transactions without a category, newest first, excluding transfers between own
        accounts. Limit 1-500."""
        with open_session() as session:
            views = queries.uncategorized_transactions(session, limit)
        return {"transactions": [_transaction(view) for view in views]}

    @server.tool(annotations=CHANGES)
    def set_category(
        transaction_id: int, category: int, create_rule: bool = False
    ) -> dict[str, Any]:
        """Set the category of a transaction by hand. With create_rule, also add a rule for the
        same counterparty (or description) and apply it to other transactions."""
        with open_session() as session:
            change = service.set_category(session, clock, transaction_id, category, create_rule)
            session.commit()
        return {
            "transaction_id": change.transaction_id,
            "category_id": change.category_id,
            "rule_id": change.rule_id,
            "updated": change.updated,
        }

    @server.tool(annotations=READS)
    def list_categories() -> dict[str, Any]:
        """All categories with their ids."""
        with open_session() as session:
            categories = queries.list_categories(session)
        return {"categories": [{"id": item.id, "name": item.name} for item in categories]}

    @server.tool(annotations=READS)
    def list_proposed_rules() -> dict[str, Any]:
        """Categorization rules proposed by the LLM that wait for review."""
        with open_session() as session:
            rules = queries.proposed_rules(session)
        return {
            "rules": [
                {
                    "id": rule.id,
                    "pattern": anonymize(rule.pattern),
                    "field": rule.field.value,
                    "match_type": rule.match_type.value,
                    "category_id": rule.category_id,
                    "category": rule.category,
                }
                for rule in rules
            ]
        }

    @server.tool(annotations=CHANGES)
    def review_rule(rule_id: int, approve: bool) -> dict[str, Any]:
        """Approve a proposed rule or reject a proposed or active rule, then apply rules."""
        with open_session() as session:
            review = service.review_rule(session, rule_id, approve)
            session.commit()
        return {"rule_id": review.rule_id, "status": review.status.value, "updated": review.updated}

    @server.tool(annotations=READS)
    def get_budget_status(month: str) -> dict[str, Any]:
        """Spending in PLN against the monthly budget of each category that has one."""
        with open_session() as session:
            statuses = queries.budget_status(session, month)
        currency = queries.BUDGET_CURRENCY
        return {
            "month": month,
            "categories": [
                {
                    "category_id": item.category_id,
                    "category": item.category,
                    "budget": format_money(item.budget_minor, currency),
                    "spent": format_money(item.spent_minor, currency),
                    "remaining": format_money(item.remaining_minor, currency),
                }
                for item in statuses
            ],
        }

    @server.tool(annotations=READS)
    def get_sync_status() -> dict[str, Any]:
        """Last bank sync, validity of the bank consent and bank accesses used today."""
        overview = queries.sync_overview(engine, clock)
        last = overview.last_sync
        consent = overview.consent
        return {
            "last_sync": None
            if last is None
            else {
                "started_at": _local(last.started_at),
                "finished_at": None if last.finished_at is None else _local(last.finished_at),
                "status": last.status.value,
                "fetched": last.fetched,
                "inserted": last.inserted,
                "error": None if last.error is None else anonymize(last.error),
            },
            "consent": None
            if consent is None
            else {
                "bank": consent.aspsp_name,
                "valid_until": _local(consent.valid_until),
                "days_left": consent.days_left,
                "expired": consent.expired,
                "expiring_soon": consent.expiring_soon,
            },
            "accesses": [
                {
                    "account_id": access.account_id,
                    "name": access.name,
                    "used": access.used,
                    "remaining": access.remaining,
                }
                for access in overview.accesses
            ],
        }

    @server.tool(annotations=READS)
    def get_balances() -> dict[str, Any]:
        """Latest known balance of each bank account and the total per currency."""
        with open_session() as session:
            overview = queries.balances(session)
        return {
            "accounts": [
                {
                    "account_id": item.account_id,
                    "name": item.name,
                    "balance": None
                    if item.amount_minor is None
                    else format_money(item.amount_minor, item.currency),
                    "as_of": None if item.as_of is None else item.as_of.isoformat(),
                }
                for item in overview.accounts
            ],
            "totals": [
                {
                    "currency": total.currency,
                    "balance": format_money(total.amount_minor, total.currency),
                }
                for total in overview.totals
            ],
        }

    return server


def _spending(item: queries.CategorySpending) -> dict[str, Any]:
    return {
        "category_id": item.category_id,
        "category": item.category,
        "spent": format_money(item.spent_minor, item.currency),
    }


def _transaction(view: queries.TransactionView) -> dict[str, Any]:
    return {
        "id": view.id,
        "date": view.booking_date.isoformat(),
        "amount": format_money(view.amount_minor, view.currency),
        "description": anonymize(view.description),
        "counterparty": None if view.counterparty is None else anonymize(view.counterparty),
        "category_id": view.category_id,
        "category": view.category,
        "internal_transfer": view.is_internal_transfer,
    }


def _local(moment: datetime) -> str:
    return moment.astimezone(LOCAL_TIMEZONE).isoformat()


def run_stdio(server: MCPServer) -> None:
    server.run("stdio")
