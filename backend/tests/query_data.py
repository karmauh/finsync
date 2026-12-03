from datetime import UTC, date, datetime

from sqlmodel import Session, func, select

from finsync.db.models import Account, Category, Transaction

CREATED = datetime(2026, 12, 1, tzinfo=UTC)


def add_account(session: Session, name: str = "Main", currency: str = "PLN") -> int:
    account = Account(
        provider="fake",
        iban_hash=f"hash-{name}",
        external_uid=f"uid-{name}",
        name=name,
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
    *,
    currency: str = "PLN",
    category_id: int | None = None,
    description: str = "x",
    counterparty: str | None = None,
    internal: bool = False,
) -> int:
    number = session.exec(select(func.count()).select_from(Transaction)).one()
    transaction = Transaction(
        account_id=account_id,
        dedup_hash=f"tx-{number}",
        booking_date=day,
        amount_minor=amount,
        currency=currency,
        description=description,
        counterparty=counterparty,
        is_internal_transfer=internal,
        category_id=category_id,
        raw_json='{"secret": "raw"}',
        created_at=CREATED,
    )
    session.add(transaction)
    session.flush()
    assert transaction.id is not None
    return transaction.id


def add_many(session: Session, account_id: int, day: date, count: int) -> None:
    for _ in range(count):
        add_tx(session, account_id, day, -100)


def set_budget(session: Session, category_id: int, budget_minor: int) -> None:
    category = session.get(Category, category_id)
    assert category is not None
    category.monthly_budget_minor = budget_minor
    session.add(category)
    session.flush()
