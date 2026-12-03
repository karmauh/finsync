from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.db.models import Account, CategorySource, Transaction
from finsync.reports.queries import Coverage, category_coverage

CREATED = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as db_session:
        yield db_session


def add_account(session: Session) -> int:
    account = Account(
        provider="fake",
        iban_hash="hash-1",
        external_uid="uid-1",
        name="Main",
        iban_masked="****1234",
        currency="PLN",
        created_at=CREATED,
    )
    session.add(account)
    session.flush()
    assert account.id is not None
    return account.id


def add_tx(session: Session, account_id: int, number: int, source: CategorySource | None) -> None:
    session.add(
        Transaction(
            account_id=account_id,
            dedup_hash=f"tx-{number}",
            booking_date=date(2026, 11, number),
            amount_minor=-1000,
            currency="PLN",
            description=f"Payment {number}",
            category_id=None if source is None else 1,
            category_source=source,
            is_internal_transfer=number == 6,
            raw_json="{}",
            created_at=CREATED,
        )
    )
    session.flush()


def test_coverage_of_empty_database_is_all_zero(session: Session) -> None:
    result = category_coverage(session)

    assert result == Coverage(total=0, rules=0, llm=0, manual=0, uncategorized=0)


def test_coverage_counts_transactions_by_category_source(session: Session) -> None:
    account = add_account(session)
    add_tx(session, account, 1, CategorySource.RULE_MANUAL)
    add_tx(session, account, 2, CategorySource.RULE_LEARNED)
    add_tx(session, account, 3, CategorySource.RULE_MANUAL)
    add_tx(session, account, 4, CategorySource.LLM)
    add_tx(session, account, 5, CategorySource.MANUAL)
    add_tx(session, account, 6, None)
    add_tx(session, account, 7, None)

    result = category_coverage(session)

    assert result == Coverage(total=7, rules=3, llm=1, manual=1, uncategorized=2)
