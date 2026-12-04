from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.db.models import Balance
from finsync.reports.queries import AccountBalance, BalanceOverview, BalanceTotal, balances
from tests.query_data import add_account

CREATED = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def add_balance(
    session: Session, account_id: int, as_of: date, amount: int, currency: str = "PLN"
) -> None:
    session.add(
        Balance(
            account_id=account_id,
            amount_minor=amount,
            currency=currency,
            as_of=as_of,
            created_at=CREATED,
        )
    )
    session.flush()


def test_balances_of_empty_database(session: Session) -> None:
    result = balances(session)

    assert result == BalanceOverview(accounts=[], totals=[])


def test_balances_take_latest_balance_of_each_account_and_total_per_currency(
    session: Session,
) -> None:
    main = add_account(session, "Main")
    savings = add_account(session, "Savings")
    euro = add_account(session, "Euro", currency="EUR")
    add_balance(session, main, date(2026, 12, 2), 123456)
    add_balance(session, main, date(2026, 11, 30), 100000)
    add_balance(session, savings, date(2026, 12, 1), 50000)
    add_balance(session, euro, date(2026, 12, 2), -2000, currency="EUR")

    result = balances(session)

    assert result == BalanceOverview(
        accounts=[
            AccountBalance(main, "Main", "PLN", 123456, date(2026, 12, 2)),
            AccountBalance(savings, "Savings", "PLN", 50000, date(2026, 12, 1)),
            AccountBalance(euro, "Euro", "EUR", -2000, date(2026, 12, 2)),
        ],
        totals=[BalanceTotal("EUR", -2000), BalanceTotal("PLN", 173456)],
    )


def test_account_without_balance_is_listed_but_not_counted(session: Session) -> None:
    main = add_account(session, "Main")
    new = add_account(session, "New")
    add_balance(session, main, date(2026, 12, 2), 1000)

    result = balances(session)

    assert result == BalanceOverview(
        accounts=[
            AccountBalance(main, "Main", "PLN", 1000, date(2026, 12, 2)),
            AccountBalance(new, "New", "PLN", None, None),
        ],
        totals=[BalanceTotal("PLN", 1000)],
    )


def test_balance_currency_wins_over_account_currency(session: Session) -> None:
    account = add_account(session, "Main", currency="PLN")
    add_balance(session, account, date(2026, 12, 2), 700, currency="EUR")

    result = balances(session)

    assert result == BalanceOverview(
        accounts=[AccountBalance(account, "Main", "EUR", 700, date(2026, 12, 2))],
        totals=[BalanceTotal("EUR", 700)],
    )


def test_latest_balance_does_not_depend_on_insert_order(session: Session) -> None:
    account = add_account(session, "Main")
    add_balance(session, account, date(2026, 11, 30), 100)
    add_balance(session, account, date(2026, 12, 2), 300)
    add_balance(session, account, date(2026, 12, 1), 200)

    result = balances(session)

    assert result.accounts == [AccountBalance(account, "Main", "PLN", 300, date(2026, 12, 2))]
