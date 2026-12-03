from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from sqlmodel import Session, col, select

from finsync.db.models import CategorySource, Transaction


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
