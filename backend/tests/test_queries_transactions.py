from collections.abc import Iterator
from datetime import date

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.db.models import Category
from finsync.reports.queries import (
    CategoryView,
    InvalidDateRangeError,
    InvalidLimitError,
    TransactionView,
    UnknownCategoryError,
    find_transactions,
    list_categories,
    uncategorized_transactions,
)
from tests.query_data import add_account, add_many, add_tx

FOOD = 1
RESTAURANTS = 2
OWN_TRANSFERS = 12
NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def test_find_transactions_without_data_is_empty(session: Session) -> None:
    result = find_transactions(session, *NOVEMBER)

    assert result == []


def test_find_transactions_lists_range_newest_first_with_category_names(session: Session) -> None:
    account = add_account(session)
    add_tx(
        session,
        account,
        date(2026, 11, 1),
        -4599,
        category_id=FOOD,
        description="Card payment",
        counterparty="Shop",
    )
    add_tx(session, account, date(2026, 11, 30), 850000, description="Salary")
    add_tx(
        session,
        account,
        date(2026, 11, 15),
        -10000,
        category_id=OWN_TRANSFERS,
        description="Own transfer",
        internal=True,
    )
    add_tx(session, account, date(2026, 10, 31), -100, description="Before")
    add_tx(session, account, date(2026, 12, 1), -100, description="After")

    result = find_transactions(session, *NOVEMBER)

    assert result == [
        TransactionView(
            id=2,
            booking_date=date(2026, 11, 30),
            amount_minor=850000,
            currency="PLN",
            description="Salary",
            counterparty=None,
            category_id=None,
            category=None,
            is_internal_transfer=False,
        ),
        TransactionView(
            id=3,
            booking_date=date(2026, 11, 15),
            amount_minor=-10000,
            currency="PLN",
            description="Own transfer",
            counterparty=None,
            category_id=OWN_TRANSFERS,
            category="Przelewy własne",
            is_internal_transfer=True,
        ),
        TransactionView(
            id=1,
            booking_date=date(2026, 11, 1),
            amount_minor=-4599,
            currency="PLN",
            description="Card payment",
            counterparty="Shop",
            category_id=FOOD,
            category="Jedzenie",
            is_internal_transfer=False,
        ),
    ]


def test_find_transactions_orders_same_day_by_newest_id(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100)
    add_tx(session, account, date(2026, 11, 3), -200)

    result = find_transactions(session, *NOVEMBER)

    assert [view.id for view in result] == [2, 1]


def test_find_transactions_filters_by_category(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 4), -200, category_id=RESTAURANTS)
    add_tx(session, account, date(2026, 11, 5), -300)

    result = find_transactions(session, *NOVEMBER, category_id=FOOD)

    assert [view.id for view in result] == [1]


def test_find_transactions_matches_query_in_description_or_counterparty_ignoring_case(
    session: Session,
) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, description="ŻABKA Z1234 WARSZAWA")
    add_tx(
        session, account, date(2026, 11, 4), -200, description="Card", counterparty="Żabka Polska"
    )
    add_tx(session, account, date(2026, 11, 5), -300, description="Biedronka")

    result = find_transactions(session, *NOVEMBER, query="żabka")

    assert [view.id for view in result] == [2, 1]


def test_find_transactions_query_does_not_match_missing_counterparty(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, description="Card", counterparty=None)

    result = find_transactions(session, *NOVEMBER, query="xxxx")

    assert result == []


def test_find_transactions_combines_category_and_query(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100, category_id=FOOD, description="Lidl")
    add_tx(session, account, date(2026, 11, 4), -200, category_id=FOOD, description="Biedronka")
    add_tx(session, account, date(2026, 11, 5), -300, category_id=RESTAURANTS, description="Lidl")

    result = find_transactions(session, *NOVEMBER, category_id=FOOD, query="lidl")

    assert [view.id for view in result] == [1]


@pytest.mark.parametrize(("limit", "expected"), [(1, [3]), (2, [3, 2]), (3, [3, 2, 1])])
def test_find_transactions_returns_at_most_limit_newest(
    session: Session, limit: int, expected: list[int]
) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100)
    add_tx(session, account, date(2026, 11, 4), -200)
    add_tx(session, account, date(2026, 11, 5), -300)

    result = find_transactions(session, *NOVEMBER, limit=limit)

    assert [view.id for view in result] == expected


def test_find_transactions_accepts_maximum_limit(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100)

    result = find_transactions(session, *NOVEMBER, limit=500)

    assert [view.id for view in result] == [1]


def test_find_transactions_returns_fifty_by_default(session: Session) -> None:
    account = add_account(session)
    add_many(session, account, date(2026, 11, 3), 51)

    result = find_transactions(session, *NOVEMBER)

    assert [view.id for view in result] == list(range(51, 1, -1))


@pytest.mark.parametrize(
    ("limit", "message"),
    [
        (0, r"^Limit must be between 1 and 500, got 0\.$"),
        (-1, r"^Limit must be between 1 and 500, got -1\.$"),
        (501, r"^Limit must be between 1 and 500, got 501\.$"),
    ],
)
def test_find_transactions_rejects_limit_out_of_range(
    session: Session, limit: int, message: str
) -> None:
    with pytest.raises(InvalidLimitError, match=message):
        find_transactions(session, *NOVEMBER, limit=limit)


def test_find_transactions_rejects_unknown_category(session: Session) -> None:
    with pytest.raises(UnknownCategoryError, match=r"^Unknown category id 99\.$"):
        find_transactions(session, *NOVEMBER, category_id=99)


def test_find_transactions_rejects_start_after_end(session: Session) -> None:
    with pytest.raises(
        InvalidDateRangeError, match=r"^Start date 2026-12-01 is after end date 2026-11-30\.$"
    ):
        find_transactions(session, date(2026, 12, 1), date(2026, 11, 30))


def test_uncategorized_lists_only_external_transactions_without_category_newest_first(
    session: Session,
) -> None:
    account = add_account(session)
    add_tx(session, account, date(2025, 1, 5), -100, description="Old", counterparty="Shop")
    add_tx(session, account, date(2026, 11, 3), -200, category_id=FOOD)
    add_tx(session, account, date(2026, 11, 4), -300, internal=True)
    add_tx(session, account, date(2026, 11, 5), 400, description="Refund")

    result = uncategorized_transactions(session)

    assert result == [
        TransactionView(
            id=4,
            booking_date=date(2026, 11, 5),
            amount_minor=400,
            currency="PLN",
            description="Refund",
            counterparty=None,
            category_id=None,
            category=None,
            is_internal_transfer=False,
        ),
        TransactionView(
            id=1,
            booking_date=date(2025, 1, 5),
            amount_minor=-100,
            currency="PLN",
            description="Old",
            counterparty="Shop",
            category_id=None,
            category=None,
            is_internal_transfer=False,
        ),
    ]


def test_uncategorized_without_data_is_empty(session: Session) -> None:
    result = uncategorized_transactions(session)

    assert result == []


@pytest.mark.parametrize(("limit", "expected"), [(1, [3]), (2, [3, 2]), (3, [3, 2, 1])])
def test_uncategorized_returns_at_most_limit_newest(
    session: Session, limit: int, expected: list[int]
) -> None:
    account = add_account(session)
    add_tx(session, account, date(2026, 11, 3), -100)
    add_tx(session, account, date(2026, 11, 4), -200)
    add_tx(session, account, date(2026, 11, 5), -300)

    result = uncategorized_transactions(session, limit=limit)

    assert [view.id for view in result] == expected


def test_uncategorized_returns_fifty_by_default(session: Session) -> None:
    account = add_account(session)
    add_many(session, account, date(2026, 11, 3), 51)

    result = uncategorized_transactions(session)

    assert [view.id for view in result] == list(range(51, 1, -1))


@pytest.mark.parametrize(
    ("limit", "message"),
    [
        (0, r"^Limit must be between 1 and 500, got 0\.$"),
        (501, r"^Limit must be between 1 and 500, got 501\.$"),
    ],
)
def test_uncategorized_rejects_limit_out_of_range(
    session: Session, limit: int, message: str
) -> None:
    with pytest.raises(InvalidLimitError, match=message):
        uncategorized_transactions(session, limit=limit)


def test_list_categories_gives_ids_and_names_in_id_order(session: Session) -> None:
    session.add(Category(name="Podróże", color="#000000"))
    session.flush()

    result = list_categories(session)

    assert result == [
        CategoryView(id=1, name="Jedzenie"),
        CategoryView(id=2, name="Restauracje"),
        CategoryView(id=3, name="Transport"),
        CategoryView(id=4, name="Paliwo"),
        CategoryView(id=5, name="Mieszkanie"),
        CategoryView(id=6, name="Rachunki"),
        CategoryView(id=7, name="Subskrypcje"),
        CategoryView(id=8, name="Zdrowie"),
        CategoryView(id=9, name="Zakupy"),
        CategoryView(id=10, name="Rozrywka"),
        CategoryView(id=11, name="Zwierzęta"),
        CategoryView(id=12, name="Przelewy własne"),
        CategoryView(id=13, name="Przychody"),
        CategoryView(id=14, name="Inne"),
        CategoryView(id=15, name="Podróże"),
    ]
