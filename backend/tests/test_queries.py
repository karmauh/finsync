from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.db.models import Account, Transaction
from finsync.reports.formatting import format_minor
from finsync.reports.queries import MonthlyTotal, monthly_totals

CREATED = datetime(2026, 11, 30, tzinfo=UTC)


def add_account(session: Session, iban_hash: str, currency: str) -> int:
    account = Account(
        provider="fake",
        iban_hash=iban_hash,
        external_uid=iban_hash,
        name=iban_hash,
        iban_masked="****0000",
        currency=currency,
        created_at=CREATED,
    )
    session.add(account)
    session.flush()
    assert account.id is not None
    return account.id


def add_tx(
    session: Session,
    account_id: int,
    day: date,
    amount: int,
    currency: str = "PLN",
    internal: bool = False,
) -> None:
    session.add(
        Transaction(
            account_id=account_id,
            dedup_hash=f"{account_id}-{day}-{amount}-{internal}",
            booking_date=day,
            amount_minor=amount,
            currency=currency,
            description="x",
            is_internal_transfer=internal,
            raw_json="{}",
            created_at=CREATED,
        )
    )


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def test_no_transactions_give_no_totals(session: Session) -> None:
    result = monthly_totals(session)

    assert result == []


def test_month_totals_split_income_and_expenses(session: Session) -> None:
    pln = add_account(session, "pln", "PLN")
    add_tx(session, pln, date(2026, 11, 1), -250000)
    add_tx(session, pln, date(2026, 11, 10), 850000)
    add_tx(session, pln, date(2026, 11, 20), -4599)

    result = monthly_totals(session)

    assert result == [
        MonthlyTotal(month="2026-11", currency="PLN", income_minor=850000, expenses_minor=-254599)
    ]


def test_totals_are_grouped_by_month_and_currency_in_sorted_order(session: Session) -> None:
    pln = add_account(session, "pln", "PLN")
    eur = add_account(session, "eur", "EUR")
    add_tx(session, pln, date(2026, 11, 2), -100)
    add_tx(session, pln, date(2026, 10, 31), -200)
    add_tx(session, eur, date(2026, 10, 15), 300, currency="EUR")
    add_tx(session, pln, date(2026, 10, 1), 400)

    result = monthly_totals(session)

    assert result == [
        MonthlyTotal(month="2026-10", currency="EUR", income_minor=300, expenses_minor=0),
        MonthlyTotal(month="2026-10", currency="PLN", income_minor=400, expenses_minor=-200),
        MonthlyTotal(month="2026-11", currency="PLN", income_minor=0, expenses_minor=-100),
    ]


def test_internal_transfers_are_excluded_from_totals(session: Session) -> None:
    pln = add_account(session, "pln", "PLN")
    add_tx(session, pln, date(2026, 11, 15), -100000, internal=True)
    add_tx(session, pln, date(2026, 11, 16), -500)

    result = monthly_totals(session)

    assert result == [
        MonthlyTotal(month="2026-11", currency="PLN", income_minor=0, expenses_minor=-500)
    ]


def test_month_with_only_internal_transfers_is_omitted(session: Session) -> None:
    pln = add_account(session, "pln", "PLN")
    add_tx(session, pln, date(2026, 11, 15), -100000, internal=True)

    result = monthly_totals(session)

    assert result == []


def test_date_range_is_inclusive_on_both_ends(session: Session) -> None:
    pln = add_account(session, "pln", "PLN")
    add_tx(session, pln, date(2026, 10, 31), -1)
    add_tx(session, pln, date(2026, 11, 1), -10)
    add_tx(session, pln, date(2026, 11, 30), -100)
    add_tx(session, pln, date(2026, 12, 1), -1000)

    result = monthly_totals(session, date_from=date(2026, 11, 1), date_to=date(2026, 11, 30))

    assert result == [
        MonthlyTotal(month="2026-11", currency="PLN", income_minor=0, expenses_minor=-110)
    ]


@pytest.mark.parametrize(
    ("income", "expenses", "expected"),
    [(850000, -254599, 595401), (0, -100, -100), (300, 0, 300), (0, 0, 0)],
)
def test_net_is_income_plus_expenses(income: int, expenses: int, expected: int) -> None:
    total = MonthlyTotal(
        month="2026-11", currency="PLN", income_minor=income, expenses_minor=expenses
    )

    result = total.net_minor

    assert result == expected


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (0, "0.00"),
        (1, "0.01"),
        (5, "0.05"),
        (10, "0.10"),
        (99, "0.99"),
        (100, "1.00"),
        (101, "1.01"),
        (123456, "1234.56"),
        (-1, "-0.01"),
        (-5, "-0.05"),
        (-100, "-1.00"),
        (-123456, "-1234.56"),
    ],
)
def test_format_minor_renders_two_decimal_places(amount: int, expected: str) -> None:
    result = format_minor(amount)

    assert result == expected


def test_incomes_of_one_month_are_summed(session: Session) -> None:
    pln = add_account(session, "pln", "PLN")
    add_tx(session, pln, date(2026, 11, 10), 850000)
    add_tx(session, pln, date(2026, 11, 18), 15999)

    result = monthly_totals(session)

    assert result == [
        MonthlyTotal(month="2026-11", currency="PLN", income_minor=865999, expenses_minor=0)
    ]


@pytest.mark.parametrize(
    ("amount", "income", "expenses"),
    [(1, 1, 0), (-1, 0, -1)],
    ids=["smallest-income", "smallest-expense"],
)
def test_smallest_amounts_are_classified_by_sign(
    session: Session, amount: int, income: int, expenses: int
) -> None:
    pln = add_account(session, "pln", "PLN")
    add_tx(session, pln, date(2026, 11, 10), amount)

    result = monthly_totals(session)

    assert result == [
        MonthlyTotal(month="2026-11", currency="PLN", income_minor=income, expenses_minor=expenses)
    ]
