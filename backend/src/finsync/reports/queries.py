import calendar
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import ColumnElement, Engine
from sqlmodel import Session, col, func, select

from finsync.clock import Clock
from finsync.consents import ConsentReport, consent_report
from finsync.db.models import (
    Account,
    Balance,
    Category,
    CategorySource,
    MatchType,
    Rule,
    RuleField,
    RuleStatus,
    SyncRun,
    SyncStatus,
    Transaction,
)
from finsync.sync.budget import DAILY_ACCESS_LIMIT, AccessBudget

DEFAULT_LIMIT = 50
MAX_LIMIT = 500
TOP_CATEGORIES = 5
BUDGET_CURRENCY = "PLN"

_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


class InvalidMonthError(ValueError):
    def __init__(self, month: str) -> None:
        super().__init__(f"Month must be in YYYY-MM format, got {month!r}.")


class InvalidLimitError(ValueError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"Limit must be between 1 and {MAX_LIMIT}, got {limit}.")


class InvalidDateRangeError(ValueError):
    def __init__(self, date_from: date, date_to: date) -> None:
        super().__init__(f"Start date {date_from} is after end date {date_to}.")


class UnknownCategoryError(ValueError):
    def __init__(self, category_id: int) -> None:
        super().__init__(f"Unknown category id {category_id}.")


@dataclass(frozen=True)
class Coverage:
    total: int
    rules: int
    llm: int
    manual: int
    uncategorized: int


def category_coverage(session: Session) -> Coverage:
    counts: dict[str | None, int] = defaultdict(int)
    for source in session.exec(select(Transaction.category_source)):
        counts[source] += 1
    return Coverage(
        total=sum(counts.values()),
        rules=counts[CategorySource.RULE_MANUAL] + counts[CategorySource.RULE_LEARNED],
        llm=counts[CategorySource.LLM],
        manual=counts[CategorySource.MANUAL],
        uncategorized=counts[None],
    )


@dataclass(frozen=True)
class MonthlyTotal:
    month: str
    currency: str
    income_minor: int
    expenses_minor: int

    @property
    def net_minor(self) -> int:
        return self.income_minor + self.expenses_minor


def monthly_totals(
    session: Session, date_from: date | None = None, date_to: date | None = None
) -> list[MonthlyTotal]:
    query = select(
        col(Transaction.booking_date), col(Transaction.currency), col(Transaction.amount_minor)
    ).where(col(Transaction.is_internal_transfer).is_(False))
    if date_from is not None:
        query = query.where(Transaction.booking_date >= date_from)
    if date_to is not None:
        query = query.where(Transaction.booking_date <= date_to)
    income: defaultdict[tuple[str, str], int] = defaultdict(int)
    expenses: defaultdict[tuple[str, str], int] = defaultdict(int)
    for booking_date, currency, amount in session.exec(query):
        key = (booking_date.strftime("%Y-%m"), currency)
        if amount > 0:
            income[key] += amount
        else:
            expenses[key] += amount
    return [
        MonthlyTotal(
            month=month,
            currency=currency,
            income_minor=income[(month, currency)],
            expenses_minor=expenses[(month, currency)],
        )
        for month, currency in sorted(income.keys() | expenses.keys())
    ]


def month_range(month: str) -> tuple[date, date]:
    match = _MONTH.match(month)
    if match is None or not 1 <= int(match.group(2)) <= 12:
        raise InvalidMonthError(month)
    year, number = int(match.group(1)), int(match.group(2))
    last_day = calendar.monthrange(year, number)[1]
    return date(year, number, 1), date(year, number, last_day)


def _check_range(date_from: date, date_to: date) -> None:
    if date_from > date_to:
        raise InvalidDateRangeError(date_from, date_to)


def _check_limit(limit: int) -> None:
    if not 1 <= limit <= MAX_LIMIT:
        raise InvalidLimitError(limit)


def _category_order(category_id: int | None) -> tuple[bool, int]:
    return category_id is None, category_id or 0


def _spent(
    session: Session, date_from: date, date_to: date
) -> dict[tuple[str, int | None], tuple[str | None, int]]:
    query = (
        select(
            col(Transaction.currency),
            col(Transaction.category_id),
            col(Category.name),
            func.sum(-col(Transaction.amount_minor)),
        )
        .outerjoin(Category, col(Category.id) == col(Transaction.category_id))
        .where(
            col(Transaction.is_internal_transfer).is_(False),
            col(Transaction.amount_minor) < 0,
            col(Transaction.booking_date) >= date_from,
            col(Transaction.booking_date) <= date_to,
        )
        .group_by(col(Transaction.currency), col(Transaction.category_id), col(Category.name))
    )
    return {
        (currency, category_id): (name, spent)
        for currency, category_id, name, spent in session.exec(query)
    }


@dataclass(frozen=True)
class CategorySpending:
    category_id: int | None
    category: str | None
    currency: str
    spent_minor: int


def spending_by_category(
    session: Session, date_from: date, date_to: date
) -> list[CategorySpending]:
    _check_range(date_from, date_to)
    spending = [
        CategorySpending(
            category_id=category_id, category=name, currency=currency, spent_minor=spent
        )
        for (currency, category_id), (name, spent) in _spent(session, date_from, date_to).items()
    ]
    return sorted(
        spending,
        key=lambda item: (item.currency, -item.spent_minor, *_category_order(item.category_id)),
    )


@dataclass(frozen=True)
class MonthSummary:
    month: str
    totals: list[MonthlyTotal]
    top_categories: list[CategorySpending]


def _top_per_currency(spending: Iterable[CategorySpending], top: int) -> list[CategorySpending]:
    taken: defaultdict[str, int] = defaultdict(int)
    result = []
    for item in spending:
        if taken[item.currency] < top:
            taken[item.currency] += 1
            result.append(item)
    return result


def month_summary(session: Session, month: str, top: int = TOP_CATEGORIES) -> MonthSummary:
    date_from, date_to = month_range(month)
    return MonthSummary(
        month=month,
        totals=monthly_totals(session, date_from, date_to),
        top_categories=_top_per_currency(spending_by_category(session, date_from, date_to), top),
    )


@dataclass(frozen=True)
class CategoryComparison:
    category_id: int | None
    category: str | None
    currency: str
    spent_a_minor: int
    spent_b_minor: int
    change_minor: int


@dataclass(frozen=True)
class MonthComparison:
    month_a: str
    month_b: str
    categories: list[CategoryComparison]


def compare_months(session: Session, month_a: str, month_b: str) -> MonthComparison:
    spent_a = _spent(session, *month_range(month_a))
    spent_b = _spent(session, *month_range(month_b))
    keys = sorted(
        spent_a.keys() | spent_b.keys(),
        key=lambda key: (key[0], *_category_order(key[1])),
    )
    categories = []
    for currency, category_id in keys:
        name, amount_a = spent_a.get((currency, category_id), (None, 0))
        name_b, amount_b = spent_b.get((currency, category_id), (name, 0))
        categories.append(
            CategoryComparison(
                category_id=category_id,
                category=name_b,
                currency=currency,
                spent_a_minor=amount_a,
                spent_b_minor=amount_b,
                change_minor=amount_b - amount_a,
            )
        )
    return MonthComparison(month_a=month_a, month_b=month_b, categories=categories)


@dataclass(frozen=True)
class TransactionView:
    id: int
    booking_date: date
    amount_minor: int
    currency: str
    description: str
    counterparty: str | None
    category_id: int | None
    category: str | None
    is_internal_transfer: bool


def _transaction_views(session: Session, *conditions: ColumnElement[bool]) -> list[TransactionView]:
    query = (
        select(Transaction, col(Category.name))
        .outerjoin(Category, col(Category.id) == col(Transaction.category_id))
        .where(*conditions)
        .order_by(col(Transaction.booking_date).desc(), col(Transaction.id).desc())
    )
    return [
        TransactionView(
            id=transaction_id,
            booking_date=transaction.booking_date,
            amount_minor=transaction.amount_minor,
            currency=transaction.currency,
            description=transaction.description,
            counterparty=transaction.counterparty,
            category_id=transaction.category_id,
            category=name,
            is_internal_transfer=transaction.is_internal_transfer,
        )
        for transaction, name in session.exec(query)
        if (transaction_id := transaction.id) is not None
    ]


def _matches(view: TransactionView, query: str) -> bool:
    needle = query.casefold()
    return needle in view.description.casefold() or needle in (view.counterparty or "").casefold()


def find_transactions(
    session: Session,
    date_from: date,
    date_to: date,
    category_id: int | None = None,
    query: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> list[TransactionView]:
    _check_limit(limit)
    _check_range(date_from, date_to)
    conditions = [
        col(Transaction.booking_date) >= date_from,
        col(Transaction.booking_date) <= date_to,
    ]
    if category_id is not None:
        if session.get(Category, category_id) is None:
            raise UnknownCategoryError(category_id)
        conditions.append(col(Transaction.category_id) == category_id)
    views = _transaction_views(session, *conditions)
    if query is not None:
        views = [view for view in views if _matches(view, query)]
    return views[:limit]


def uncategorized_transactions(
    session: Session, limit: int = DEFAULT_LIMIT
) -> list[TransactionView]:
    _check_limit(limit)
    views = _transaction_views(
        session,
        col(Transaction.category_id).is_(None),
        col(Transaction.is_internal_transfer).is_(False),
    )
    return views[:limit]


@dataclass(frozen=True)
class CategoryView:
    id: int
    name: str


def list_categories(session: Session) -> list[CategoryView]:
    categories = session.exec(select(Category).order_by(col(Category.id))).all()
    return [
        CategoryView(id=category_id, name=category.name)
        for category in categories
        if (category_id := category.id) is not None
    ]


@dataclass(frozen=True)
class BudgetStatus:
    category_id: int
    category: str
    budget_minor: int
    spent_minor: int
    remaining_minor: int


def budget_status(session: Session, month: str) -> list[BudgetStatus]:
    spent = _spent(session, *month_range(month))
    categories = session.exec(select(Category).order_by(col(Category.id))).all()
    return [
        BudgetStatus(
            category_id=category_id,
            category=category.name,
            budget_minor=budget,
            spent_minor=amount,
            remaining_minor=budget - amount,
        )
        for category in categories
        if (category_id := category.id) is not None
        and (budget := category.monthly_budget_minor) is not None
        for amount in [spent.get((BUDGET_CURRENCY, category_id), (None, 0))[1]]
    ]


@dataclass(frozen=True)
class LastSync:
    started_at: datetime
    finished_at: datetime | None
    status: SyncStatus
    fetched: int
    inserted: int
    error: str | None


@dataclass(frozen=True)
class AccountAccess:
    account_id: int
    name: str
    used: int
    remaining: int


@dataclass(frozen=True)
class SyncOverview:
    last_sync: LastSync | None
    consent: ConsentReport | None
    accesses: list[AccountAccess]


def sync_overview(
    engine: Engine, clock: Clock, daily_limit: int = DAILY_ACCESS_LIMIT
) -> SyncOverview:
    budget = AccessBudget(engine, clock, daily_limit)
    with Session(engine) as session:
        run = session.exec(
            select(SyncRun).order_by(col(SyncRun.started_at).desc(), col(SyncRun.id).desc())
        ).first()
        accounts = session.exec(select(Account).order_by(col(Account.id))).all()
    last_sync = (
        None
        if run is None
        else LastSync(
            started_at=run.started_at,
            finished_at=run.finished_at,
            status=run.status,
            fetched=run.fetched,
            inserted=run.inserted,
            error=run.error,
        )
    )
    accesses = [
        AccountAccess(
            account_id=account_id,
            name=account.name,
            used=budget.used(account_id),
            remaining=budget.remaining(account_id),
        )
        for account in accounts
        if (account_id := account.id) is not None
    ]
    return SyncOverview(
        last_sync=last_sync, consent=consent_report(engine, clock), accesses=accesses
    )


@dataclass(frozen=True)
class AccountBalance:
    account_id: int
    name: str
    currency: str
    amount_minor: int | None
    as_of: date | None


@dataclass(frozen=True)
class BalanceTotal:
    currency: str
    amount_minor: int


@dataclass(frozen=True)
class BalanceOverview:
    accounts: list[AccountBalance]
    totals: list[BalanceTotal]


def balances(session: Session) -> BalanceOverview:
    accounts = session.exec(select(Account).order_by(col(Account.id))).all()
    rows: list[AccountBalance] = []
    totals: defaultdict[str, int] = defaultdict(int)
    for account in accounts:
        if (account_id := account.id) is None:
            continue
        latest = session.exec(
            select(Balance)
            .where(Balance.account_id == account_id)
            .order_by(col(Balance.as_of).desc())
        ).first()
        if latest is None:
            rows.append(AccountBalance(account_id, account.name, account.currency, None, None))
            continue
        rows.append(
            AccountBalance(
                account_id, account.name, latest.currency, latest.amount_minor, latest.as_of
            )
        )
        totals[latest.currency] += latest.amount_minor
    return BalanceOverview(
        accounts=rows,
        totals=[BalanceTotal(currency, totals[currency]) for currency in sorted(totals)],
    )


@dataclass(frozen=True)
class RuleView:
    id: int
    pattern: str
    field: RuleField
    match_type: MatchType
    category_id: int
    category: str


def proposed_rules(session: Session) -> list[RuleView]:
    query = (
        select(Rule, col(Category.name))
        .join(Category, col(Category.id) == col(Rule.category_id))
        .where(col(Rule.status) == RuleStatus.PROPOSED)
        .order_by(col(Rule.id))
    )
    return [
        RuleView(
            id=rule_id,
            pattern=rule.pattern,
            field=rule.field,
            match_type=rule.match_type,
            category_id=rule.category_id,
            category=name,
        )
        for rule, name in session.exec(query)
        if (rule_id := rule.id) is not None
    ]
