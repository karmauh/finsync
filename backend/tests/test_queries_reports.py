from collections.abc import Iterator
from datetime import date

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.reports.queries import (
    BudgetStatus,
    CategoryComparison,
    CategorySpending,
    InvalidDateRangeError,
    InvalidMonthError,
    MonthComparison,
    MonthlyTotal,
    MonthSummary,
    budget_status,
    compare_months,
    month_range,
    month_summary,
    spending_by_category,
)
from tests.query_data import add_account, add_tx, set_budget

FOOD = 1
RESTAURANTS = 2
TRANSPORT = 3
FUEL = 4
HOUSING = 5
BILLS = 6
OWN_TRANSFERS = 12
INCOME = 13


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        ("2026-11", (date(2026, 11, 1), date(2026, 11, 30))),
        ("2026-12", (date(2026, 12, 1), date(2026, 12, 31))),
        ("2026-01", (date(2026, 1, 1), date(2026, 1, 31))),
        ("2026-02", (date(2026, 2, 1), date(2026, 2, 28))),
        ("2028-02", (date(2028, 2, 1), date(2028, 2, 29))),
    ],
)
def test_month_range_gives_first_and_last_day(month: str, expected: tuple[date, date]) -> None:
    result = month_range(month)

    assert result == expected


@pytest.mark.parametrize(
    ("month", "message"),
    [
        ("2026-13", r"^Month must be in YYYY-MM format, got '2026-13'\.$"),
        ("2026-00", r"^Month must be in YYYY-MM format, got '2026-00'\.$"),
        ("2026-1", r"^Month must be in YYYY-MM format, got '2026-1'\.$"),
        ("26-11", r"^Month must be in YYYY-MM format, got '26-11'\.$"),
        ("2026-11-01", r"^Month must be in YYYY-MM format, got '2026-11-01'\.$"),
        ("2026/11", r"^Month must be in YYYY-MM format, got '2026/11'\.$"),
        ("abcd-ef", r"^Month must be in YYYY-MM format, got 'abcd-ef'\.$"),
        ("", r"^Month must be in YYYY-MM format, got ''\.$"),
    ],
)
def test_month_range_rejects_invalid_month(month: str, message: str) -> None:
    with pytest.raises(InvalidMonthError, match=message):
        month_range(month)


def test_spending_without_transactions_is_empty(session: Session) -> None:
    result = spending_by_category(session, date(2026, 11, 1), date(2026, 11, 30))

    assert result == []


def test_spending_sums_expenses_per_category_within_inclusive_range(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 1), -1000, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 30), -500, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 15), -3000, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 16), -200)
    add_tx(session, account, date(2026, 11, 10), 5000, category_id=INCOME)
    add_tx(session, account, date(2026, 11, 11), -10000, category_id=OWN_TRANSFERS, internal=True)
    add_tx(session, account, date(2026, 10, 31), -700, category_id=FOOD)
    add_tx(session, account, date(2026, 12, 1), -700, category_id=FOOD)

    result = spending_by_category(session, date(2026, 11, 1), date(2026, 11, 30))

    assert result == [
        CategorySpending(
            category_id=RESTAURANTS, category="Restauracje", currency="PLN", spent_minor=3000
        ),
        CategorySpending(category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=1500),
        CategorySpending(category_id=None, category=None, currency="PLN", spent_minor=200),
    ]


def test_spending_ignores_refunds_in_expense_category(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -1000, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 4), 300, category_id=FOOD)

    result = spending_by_category(session, date(2026, 11, 1), date(2026, 11, 30))

    assert result == [
        CategorySpending(category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=1000)
    ]


def test_spending_ignores_zero_amount_transactions(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), 0, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 4), -100, category_id=RESTAURANTS)

    result = spending_by_category(session, date(2026, 11, 1), date(2026, 11, 30))

    assert result == [
        CategorySpending(
            category_id=RESTAURANTS, category="Restauracje", currency="PLN", spent_minor=100
        )
    ]


def test_spending_is_split_by_currency_in_currency_order(session: Session) -> None:
    pln = add_account(session, "Main", "PLN")
    eur = add_account(session, "Euro", "EUR")
    add_tx(session, pln, date(2026, 11, 3), -100, category_id=FOOD)
    add_tx(session, eur, date(2026, 11, 3), -50, currency="EUR", category_id=FOOD)

    result = spending_by_category(session, date(2026, 11, 1), date(2026, 11, 30))

    assert result == [
        CategorySpending(category_id=FOOD, category="Jedzenie", currency="EUR", spent_minor=50),
        CategorySpending(category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=100),
    ]


def test_spending_ties_are_ordered_by_category_id_with_uncategorized_last(
    session: Session,
) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=TRANSPORT)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD)

    result = spending_by_category(session, date(2026, 11, 1), date(2026, 11, 30))

    assert result == [
        CategorySpending(category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=100),
        CategorySpending(
            category_id=TRANSPORT, category="Transport", currency="PLN", spent_minor=100
        ),
        CategorySpending(category_id=None, category=None, currency="PLN", spent_minor=100),
    ]


def test_spending_accepts_single_day_range(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 4), -900, category_id=FOOD)

    result = spending_by_category(session, date(2026, 11, 3), date(2026, 11, 3))

    assert result == [
        CategorySpending(category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=100)
    ]


def test_spending_rejects_start_after_end(session: Session) -> None:
    with pytest.raises(
        InvalidDateRangeError, match=r"^Start date 2026-11-02 is after end date 2026-11-01\.$"
    ):
        spending_by_category(session, date(2026, 11, 2), date(2026, 11, 1))


def test_summary_of_empty_month_has_no_totals(session: Session) -> None:
    result = month_summary(session, "2026-11")

    assert result == MonthSummary(month="2026-11", totals=[], top_categories=[])


def test_summary_gives_totals_without_own_transfers_and_top_categories(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 10), 850000, category_id=INCOME)
    add_tx(session, account, date(2026, 11, 11), -2000, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 12), -3000, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 13), -1000, category_id=TRANSPORT)
    add_tx(session, account, date(2026, 11, 14), -5000, category_id=OWN_TRANSFERS, internal=True)
    add_tx(session, account, date(2026, 10, 31), -9000, category_id=FOOD)

    result = month_summary(session, "2026-11", top=2)

    assert result == MonthSummary(
        month="2026-11",
        totals=[
            MonthlyTotal(month="2026-11", currency="PLN", income_minor=850000, expenses_minor=-6000)
        ],
        top_categories=[
            CategorySpending(
                category_id=RESTAURANTS, category="Restauracje", currency="PLN", spent_minor=3000
            ),
            CategorySpending(
                category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=2000
            ),
        ],
    )


def test_summary_ignores_transactions_after_month_end(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 30), -100, category_id=FOOD)
    add_tx(session, account, date(2026, 12, 1), 5000, category_id=INCOME)
    add_tx(session, account, date(2026, 12, 1), -900, category_id=FOOD)

    result = month_summary(session, "2026-11")

    assert result == MonthSummary(
        month="2026-11",
        totals=[MonthlyTotal(month="2026-11", currency="PLN", income_minor=0, expenses_minor=-100)],
        top_categories=[
            CategorySpending(category_id=FOOD, category="Jedzenie", currency="PLN", spent_minor=100)
        ],
    )


def test_summary_limits_top_categories_per_currency(session: Session) -> None:
    pln = add_account(session, "Main", "PLN")
    eur = add_account(session, "Euro", "EUR")
    add_tx(session, pln, date(2026, 11, 3), -100, category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 3), -200, category_id=RESTAURANTS)
    add_tx(session, eur, date(2026, 11, 3), -50, currency="EUR", category_id=TRANSPORT)
    add_tx(session, eur, date(2026, 11, 3), -70, currency="EUR", category_id=FUEL)

    result = month_summary(session, "2026-11", top=1)

    assert result == MonthSummary(
        month="2026-11",
        totals=[
            MonthlyTotal(month="2026-11", currency="EUR", income_minor=0, expenses_minor=-120),
            MonthlyTotal(month="2026-11", currency="PLN", income_minor=0, expenses_minor=-300),
        ],
        top_categories=[
            CategorySpending(category_id=FUEL, category="Paliwo", currency="EUR", spent_minor=70),
            CategorySpending(
                category_id=RESTAURANTS, category="Restauracje", currency="PLN", spent_minor=200
            ),
        ],
    )


def test_summary_shows_five_top_categories_by_default(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 3), -200, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 3), -300, category_id=TRANSPORT)
    add_tx(session, account, date(2026, 11, 3), -400, category_id=FUEL)
    add_tx(session, account, date(2026, 11, 3), -500, category_id=HOUSING)
    add_tx(session, account, date(2026, 11, 3), -600, category_id=BILLS)

    result = month_summary(session, "2026-11")

    assert result.top_categories == [
        CategorySpending(category_id=BILLS, category="Rachunki", currency="PLN", spent_minor=600),
        CategorySpending(
            category_id=HOUSING, category="Mieszkanie", currency="PLN", spent_minor=500
        ),
        CategorySpending(category_id=FUEL, category="Paliwo", currency="PLN", spent_minor=400),
        CategorySpending(
            category_id=TRANSPORT, category="Transport", currency="PLN", spent_minor=300
        ),
        CategorySpending(
            category_id=RESTAURANTS, category="Restauracje", currency="PLN", spent_minor=200
        ),
    ]


def test_summary_rejects_invalid_month(session: Session) -> None:
    with pytest.raises(InvalidMonthError, match=r"^Month must be in YYYY-MM format, got '11'\.$"):
        month_summary(session, "11")


def test_compare_months_without_data_is_empty(session: Session) -> None:
    result = compare_months(session, "2026-10", "2026-11")

    assert result == MonthComparison(month_a="2026-10", month_b="2026-11", categories=[])


def test_compare_months_gives_spending_change_per_category(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 10, 2), -25000, category_id=FOOD)
    add_tx(session, account, date(2026, 10, 20), -15000, category_id=FOOD)
    add_tx(session, account, date(2026, 10, 5), -12000, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 10, 31), -5000, category_id=TRANSPORT)
    add_tx(session, account, date(2026, 10, 10), 850000, category_id=INCOME)
    add_tx(session, account, date(2026, 10, 11), -70000, category_id=OWN_TRANSFERS, internal=True)
    add_tx(session, account, date(2026, 11, 1), -30000, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 30), -15550, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 7), -8000, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 8), -20000, category_id=FUEL)
    add_tx(session, account, date(2026, 11, 9), -1000)
    add_tx(session, account, date(2026, 11, 10), 850000, category_id=INCOME)
    add_tx(session, account, date(2026, 11, 11), -70000, category_id=OWN_TRANSFERS, internal=True)
    add_tx(session, account, date(2026, 12, 1), -99999, category_id=FOOD)

    result = compare_months(session, "2026-10", "2026-11")

    assert result == MonthComparison(
        month_a="2026-10",
        month_b="2026-11",
        categories=[
            CategoryComparison(
                category_id=FOOD,
                category="Jedzenie",
                currency="PLN",
                spent_a_minor=40000,
                spent_b_minor=45550,
                change_minor=5550,
            ),
            CategoryComparison(
                category_id=RESTAURANTS,
                category="Restauracje",
                currency="PLN",
                spent_a_minor=12000,
                spent_b_minor=8000,
                change_minor=-4000,
            ),
            CategoryComparison(
                category_id=TRANSPORT,
                category="Transport",
                currency="PLN",
                spent_a_minor=5000,
                spent_b_minor=0,
                change_minor=-5000,
            ),
            CategoryComparison(
                category_id=FUEL,
                category="Paliwo",
                currency="PLN",
                spent_a_minor=0,
                spent_b_minor=20000,
                change_minor=20000,
            ),
            CategoryComparison(
                category_id=None,
                category=None,
                currency="PLN",
                spent_a_minor=0,
                spent_b_minor=1000,
                change_minor=1000,
            ),
        ],
    )


def test_compare_months_keeps_currencies_apart(session: Session) -> None:
    pln = add_account(session, "Main", "PLN")
    eur = add_account(session, "Euro", "EUR")
    add_tx(session, eur, date(2026, 10, 3), -100, currency="EUR", category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 3), -200, category_id=FOOD)

    result = compare_months(session, "2026-10", "2026-11")

    assert result == MonthComparison(
        month_a="2026-10",
        month_b="2026-11",
        categories=[
            CategoryComparison(
                category_id=FOOD,
                category="Jedzenie",
                currency="EUR",
                spent_a_minor=100,
                spent_b_minor=0,
                change_minor=-100,
            ),
            CategoryComparison(
                category_id=FOOD,
                category="Jedzenie",
                currency="PLN",
                spent_a_minor=0,
                spent_b_minor=200,
                change_minor=200,
            ),
        ],
    )


def test_compare_months_rejects_invalid_month(session: Session) -> None:
    with pytest.raises(
        InvalidMonthError, match=r"^Month must be in YYYY-MM format, got '2026-13'\.$"
    ):
        compare_months(session, "2026-10", "2026-13")


def test_budget_status_without_budgets_is_empty(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD)

    result = budget_status(session, "2026-11")

    assert result == []


def test_budget_status_compares_pln_spending_of_month_with_budget(session: Session) -> None:
    pln = add_account(session, "Main", "PLN")
    eur = add_account(session, "Euro", "EUR")
    set_budget(session, FOOD, 100000)
    set_budget(session, TRANSPORT, 20000)
    add_tx(session, pln, date(2026, 11, 1), -30000, category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 30), -45000, category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 5), 500, category_id=FOOD)
    add_tx(session, eur, date(2026, 11, 6), -1000, currency="EUR", category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 7), -9000, category_id=FOOD, internal=True)
    add_tx(session, pln, date(2026, 10, 31), -7000, category_id=FOOD)
    add_tx(session, pln, date(2026, 11, 8), -999, category_id=RESTAURANTS)

    result = budget_status(session, "2026-11")

    assert result == [
        BudgetStatus(
            category_id=FOOD,
            category="Jedzenie",
            budget_minor=100000,
            spent_minor=75000,
            remaining_minor=25000,
        ),
        BudgetStatus(
            category_id=TRANSPORT,
            category="Transport",
            budget_minor=20000,
            spent_minor=0,
            remaining_minor=20000,
        ),
    ]


def test_budget_status_shows_overspending_as_negative_remaining(session: Session) -> None:
    account = add_account(session)
    set_budget(session, FOOD, 10000)
    add_tx(session, account, date(2026, 11, 3), -12500, category_id=FOOD)

    result = budget_status(session, "2026-11")

    assert result == [
        BudgetStatus(
            category_id=FOOD,
            category="Jedzenie",
            budget_minor=10000,
            spent_minor=12500,
            remaining_minor=-2500,
        )
    ]


def test_budget_status_rejects_invalid_month(session: Session) -> None:
    with pytest.raises(
        InvalidMonthError, match=r"^Month must be in YYYY-MM format, got '2026-1'\.$"
    ):
        budget_status(session, "2026-1")
