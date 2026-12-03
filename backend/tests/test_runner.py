from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, func, select

from finsync.db.models import Account, Balance, SyncRun, Transaction
from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from finsync.sync.runner import (
    DEFAULT_LOOKBACK_DAYS,
    OVERLAP_DAYS,
    AccountSyncResult,
    SyncResult,
    SyncRunner,
)
from tests.fakes import FakeBankProvider, FixedClock

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
SALT = "test-salt"
IBAN_HASH = "2ef8fe4445e8a5180e36b0ee4433f3eb931dc34aed68055f340752245bfdb766"
ZABKA_HASH = "1796da2cd5e406db7f161789e80d041819e3d04de9fd10f30376d5278149b90c"

MAIN = BankAccount(
    external_uid="uid-1",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Main",
    currency="PLN",
)
SAVINGS = BankAccount(
    external_uid="uid-2",
    iban="PL00 1234 5678 9012 3456 7890 5678",
    name="Savings",
    currency="EUR",
)


def tx(
    day: date,
    amount: int,
    description: str,
    external_id: str | None = None,
    currency: str = "PLN",
) -> BankTransaction:
    return BankTransaction(
        external_id=external_id,
        booking_date=day,
        value_date=day,
        amount_minor=amount,
        currency=currency,
        description=description,
        counterparty=None,
    )


THREE_TRANSACTIONS = [
    tx(date(2026, 11, 24), -250000, "Czynsz"),
    tx(date(2026, 11, 27), 850000, "Wynagrodzenie"),
    tx(date(2026, 11, 29), -4599, "Biedronka"),
]


def make_provider(transactions: list[BankTransaction] | None = None) -> FakeBankProvider:
    return FakeBankProvider(
        accounts=[MAIN],
        transactions={"uid-1": list(THREE_TRANSACTIONS if transactions is None else transactions)},
        balances={
            "uid-1": BankBalance(amount_minor=1_000_000, currency="PLN", as_of=date(2026, 11, 30))
        },
    )


def make_runner(
    engine: Engine,
    provider: FakeBankProvider,
    clock: FixedClock,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    overlap_days: int = OVERLAP_DAYS,
) -> SyncRunner:
    return SyncRunner(
        engine=engine,
        provider=provider,
        clock=clock,
        iban_salt=SALT,
        lookback_days=lookback_days,
        overlap_days=overlap_days,
    )


def count(engine: Engine, model: type[Transaction] | type[Account] | type[Balance]) -> int:
    with Session(engine) as session:
        return session.exec(select(func.count()).select_from(model)).one()


def test_first_sync_stores_every_fetched_transaction(engine: Engine) -> None:
    runner = make_runner(engine, make_provider(), FixedClock(NOW))

    result = runner.run()

    assert result == SyncResult(
        accounts=(AccountSyncResult(iban_masked="****1234", currency="PLN", fetched=3, inserted=3),)
    )
    with Session(engine) as session:
        rows = session.exec(
            select(
                col(Transaction.booking_date),
                col(Transaction.amount_minor),
                col(Transaction.description),
            ).order_by(col(Transaction.booking_date))
        ).all()
    assert rows == [
        (date(2026, 11, 24), -250000, "Czynsz"),
        (date(2026, 11, 27), 850000, "Wynagrodzenie"),
        (date(2026, 11, 29), -4599, "Biedronka"),
    ]


def test_stored_transaction_keeps_all_bank_fields_and_dedup_hash(engine: Engine) -> None:
    zabka = BankTransaction(
        external_id=None,
        booking_date=date(2026, 11, 3),
        value_date=date(2026, 11, 2),
        amount_minor=-599,
        currency="PLN",
        description="ZABKA Z1234",
        counterparty="Zabka Polska",
        raw={"id": "x"},
    )
    runner = make_runner(engine, make_provider([zabka]), FixedClock(NOW))

    runner.run()

    with Session(engine) as session:
        stored = session.exec(select(Transaction)).all()
        account_id = session.exec(select(Account.id)).first()
    assert [row.model_dump(exclude={"id"}) for row in stored] == [
        {
            "account_id": account_id,
            "external_id": None,
            "dedup_hash": ZABKA_HASH,
            "booking_date": date(2026, 11, 3),
            "value_date": date(2026, 11, 2),
            "amount_minor": -599,
            "currency": "PLN",
            "description": "ZABKA Z1234",
            "counterparty": "Zabka Polska",
            "is_internal_transfer": False,
            "category_id": None,
            "category_source": None,
            "raw_json": '{"id": "x"}',
            "created_at": NOW,
        }
    ]


def test_account_is_stored_with_hashed_and_masked_iban_only(engine: Engine) -> None:
    runner = make_runner(engine, make_provider(), FixedClock(NOW))

    runner.run()

    with Session(engine) as session:
        accounts = session.exec(select(Account)).all()
    assert [row.model_dump(exclude={"id"}) for row in accounts] == [
        {
            "provider": "fake",
            "iban_hash": IBAN_HASH,
            "external_uid": "uid-1",
            "consent_id": None,
            "name": "Main",
            "iban_masked": "****1234",
            "currency": "PLN",
            "created_at": NOW,
        }
    ]


def test_repeated_sync_of_same_data_creates_no_duplicates(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()

    result = make_runner(engine, provider, FixedClock(NOW)).run()

    assert result.accounts == (
        AccountSyncResult(iban_masked="****1234", currency="PLN", fetched=3, inserted=0),
    )
    assert count(engine, Transaction) == 3


def test_new_transactions_are_added_on_next_sync(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.transactions["uid-1"].append(tx(date(2026, 11, 29), -1999, "Lidl"))

    result = make_runner(engine, provider, FixedClock(NOW)).run()

    assert result.accounts == (
        AccountSyncResult(iban_masked="****1234", currency="PLN", fetched=4, inserted=1),
    )
    assert count(engine, Transaction) == 4


def test_changed_external_uid_after_new_consent_reuses_account_without_duplicates(
    engine: Engine,
) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    renewed = replace(MAIN, external_uid="uid-new", name="Main renamed")
    provider.accounts = [renewed]
    provider.transactions = {"uid-new": list(THREE_TRANSACTIONS)}
    provider.balances = {"uid-new": provider.balances["uid-1"]}

    result = make_runner(engine, provider, FixedClock(NOW)).run()

    assert result.accounts == (
        AccountSyncResult(iban_masked="****1234", currency="PLN", fetched=3, inserted=0),
    )
    assert (count(engine, Account), count(engine, Transaction)) == (1, 3)
    with Session(engine) as session:
        account = session.exec(select(Account)).one()
    assert (account.external_uid, account.name) == ("uid-new", "Main renamed")


def test_identical_purchases_on_the_same_day_are_both_stored(engine: Engine) -> None:
    twin = tx(date(2026, 11, 3), -599, "ZABKA")
    runner = make_runner(engine, make_provider([twin, twin]), FixedClock(NOW))

    result = runner.run()

    assert result.accounts == (
        AccountSyncResult(iban_masked="****1234", currency="PLN", fetched=2, inserted=2),
    )
    assert count(engine, Transaction) == 2


def test_first_sync_requests_183_days_back_until_today(engine: Engine) -> None:
    provider = make_provider()

    make_runner(engine, provider, FixedClock(NOW)).run()

    assert provider.requests == [("uid-1", date(2026, 5, 31), date(2026, 11, 30))]


def test_next_sync_overlaps_last_successful_sync_by_seven_days(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.requests.clear()

    make_runner(engine, provider, FixedClock(LATER)).run()

    assert provider.requests == [("uid-1", date(2026, 11, 23), date(2026, 12, 10))]


def test_failed_sync_is_not_treated_as_last_successful_sync(engine: Engine) -> None:
    provider = make_provider()
    provider.failing_accounts = {MAIN.iban}
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.failing_accounts = set()
    provider.requests.clear()

    make_runner(engine, provider, FixedClock(LATER)).run()

    assert provider.requests == [("uid-1", date(2026, 6, 10), date(2026, 12, 10))]


def test_custom_lookback_and_overlap_are_respected(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW), lookback_days=1, overlap_days=2).run()

    make_runner(engine, provider, FixedClock(LATER), lookback_days=1, overlap_days=2).run()

    assert provider.requests == [
        ("uid-1", date(2026, 11, 29), date(2026, 11, 30)),
        ("uid-1", date(2026, 11, 28), date(2026, 12, 10)),
    ]


def test_successful_sync_is_logged_per_account(engine: Engine) -> None:
    runner = make_runner(engine, make_provider(), FixedClock(NOW))

    runner.run()

    with Session(engine) as session:
        runs = session.exec(select(SyncRun)).all()
        account_id = session.exec(select(Account.id)).first()
    assert [row.model_dump(exclude={"id"}) for row in runs] == [
        {
            "account_id": account_id,
            "started_at": NOW,
            "finished_at": NOW,
            "status": "success",
            "fetched": 3,
            "inserted": 3,
            "api_calls": 0,
            "error": None,
        }
    ]


def test_failure_on_one_account_does_not_stop_other_accounts(engine: Engine) -> None:
    provider = make_provider()
    provider.accounts = [MAIN, SAVINGS]
    provider.transactions["uid-2"] = [
        tx(date(2026, 11, 5), 23000, "Przelew", external_id="e-1", currency="EUR")
    ]
    provider.balances["uid-2"] = BankBalance(
        amount_minor=23000, currency="EUR", as_of=date(2026, 11, 30)
    )
    provider.failing_accounts = {MAIN.iban}

    result = make_runner(engine, provider, FixedClock(NOW)).run()

    assert result == SyncResult(
        accounts=(
            AccountSyncResult(
                iban_masked="****1234",
                currency="PLN",
                fetched=0,
                inserted=0,
                error="Consent expired.",
            ),
            AccountSyncResult(iban_masked="****5678", currency="EUR", fetched=1, inserted=1),
        )
    )
    with Session(engine) as session:
        runs = session.exec(
            select(col(SyncRun.status), col(SyncRun.error)).order_by(col(SyncRun.id))
        ).all()
    assert runs == [("failed", "Consent expired."), ("success", None)]


def test_balance_failure_rolls_back_transactions_of_that_account(engine: Engine) -> None:
    provider = make_provider()
    provider.failing_balances = {MAIN.iban}

    result = make_runner(engine, provider, FixedClock(NOW)).run()

    assert result.accounts == (
        AccountSyncResult(
            iban_masked="****1234",
            currency="PLN",
            fetched=3,
            inserted=0,
            error="Balance unavailable.",
        ),
    )
    assert count(engine, Transaction) == 0


def test_account_listing_failure_is_reported_and_logged(engine: Engine) -> None:
    provider = make_provider()
    provider.fail_listing = True

    result = make_runner(engine, provider, FixedClock(NOW)).run()

    assert result == SyncResult(accounts=(), error="Bank is unavailable.")
    with Session(engine) as session:
        run = session.exec(select(SyncRun)).one()
    assert (run.account_id, run.status, run.error, run.started_at, run.finished_at) == (
        None,
        "failed",
        "Bank is unavailable.",
        NOW,
        NOW,
    )


def test_balance_is_stored_once_per_day_and_updated_on_resync(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.balances["uid-1"] = BankBalance(
        amount_minor=990_000, currency="PLN", as_of=date(2026, 11, 30)
    )

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        rows = session.exec(
            select(col(Balance.amount_minor), col(Balance.currency), col(Balance.as_of))
        ).all()
    assert rows == [(990_000, "PLN", date(2026, 11, 30))]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (SyncResult(accounts=()), True),
        (SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 1, 1),)), True),
        (SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 0, 0, "boom"),)), False),
        (
            SyncResult(
                accounts=(
                    AccountSyncResult("****1234", "PLN", 1, 1),
                    AccountSyncResult("****5678", "EUR", 0, 0, "boom"),
                )
            ),
            False,
        ),
        (SyncResult(accounts=(), error="boom"), False),
    ],
)
def test_sync_result_is_ok_only_without_any_error(result: SyncResult, expected: bool) -> None:
    outcome = result.ok

    assert outcome is expected


def test_failed_transaction_fetch_is_logged_for_account_with_zero_counts(engine: Engine) -> None:
    provider = make_provider()
    provider.failing_accounts = {MAIN.iban}

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        account_id = session.exec(select(Account.id)).one()
        runs = [
            (run.account_id, run.status, run.fetched, run.inserted, run.error)
            for run in session.exec(select(SyncRun)).all()
        ]
    assert runs == [(account_id, "failed", 0, 0, "Consent expired.")]


def test_failed_balance_fetch_is_logged_for_account_with_fetched_count(engine: Engine) -> None:
    provider = make_provider()
    provider.failing_balances = {MAIN.iban}

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        account_id = session.exec(select(Account.id)).one()
        runs = [
            (run.account_id, run.status, run.fetched, run.inserted, run.error)
            for run in session.exec(select(SyncRun)).all()
        ]
    assert runs == [(account_id, "failed", 3, 0, "Balance unavailable.")]


def test_account_listing_failure_is_logged_with_zero_counts(engine: Engine) -> None:
    provider = make_provider()
    provider.fail_listing = True

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        counts = session.exec(select(col(SyncRun.fetched), col(SyncRun.inserted))).all()
    assert counts == [(0, 0)]


def test_next_sync_starts_from_the_most_recent_successful_sync(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    make_runner(engine, provider, FixedClock(LATER)).run()
    provider.requests.clear()

    make_runner(engine, provider, FixedClock(datetime(2026, 12, 20, 9, 0, tzinfo=UTC))).run()

    assert provider.requests == [("uid-1", date(2026, 12, 3), date(2026, 12, 20))]


def test_new_account_gets_full_lookback_despite_history_of_other_accounts(
    engine: Engine,
) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.accounts = [MAIN, SAVINGS]
    provider.transactions["uid-2"] = []
    provider.balances["uid-2"] = BankBalance(
        amount_minor=0, currency="EUR", as_of=date(2026, 12, 10)
    )
    provider.requests.clear()

    make_runner(engine, provider, FixedClock(LATER)).run()

    assert provider.requests == [
        ("uid-1", date(2026, 11, 23), date(2026, 12, 10)),
        ("uid-2", date(2026, 6, 10), date(2026, 12, 10)),
    ]


def test_external_id_from_bank_is_stored(engine: Engine) -> None:
    provider = make_provider([tx(date(2026, 11, 5), 23000, "Przelew", external_id="e-1")])

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        external_ids = session.exec(select(col(Transaction.external_id))).all()
    assert external_ids == ["e-1"]


def test_raw_payload_is_stored_with_non_ascii_characters_unescaped(engine: Engine) -> None:
    transaction = replace(tx(date(2026, 11, 5), -599, "Zakupy"), raw={"opis": "Żabka"})
    provider = make_provider([transaction])

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        raw = session.exec(select(col(Transaction.raw_json))).all()
    assert raw == ['{"opis": "Żabka"}']


def test_balances_of_different_accounts_on_same_day_are_stored_separately(
    engine: Engine,
) -> None:
    provider = make_provider()
    provider.accounts = [MAIN, SAVINGS]
    provider.transactions["uid-2"] = []
    provider.balances["uid-2"] = BankBalance(
        amount_minor=23000, currency="EUR", as_of=date(2026, 11, 30)
    )

    make_runner(engine, provider, FixedClock(NOW)).run()

    with Session(engine) as session:
        rows = session.exec(
            select(col(Balance.amount_minor), col(Balance.currency), col(Balance.as_of)).order_by(
                col(Balance.id)
            )
        ).all()
    assert rows == [(1_000_000, "PLN", date(2026, 11, 30)), (23000, "EUR", date(2026, 11, 30))]


def test_balance_of_a_new_day_is_added_next_to_previous_days(engine: Engine) -> None:
    provider = make_provider()
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.balances["uid-1"] = BankBalance(
        amount_minor=990_000, currency="PLN", as_of=date(2026, 12, 10)
    )

    make_runner(engine, provider, FixedClock(LATER)).run()

    with Session(engine) as session:
        rows = session.exec(
            select(col(Balance.amount_minor), col(Balance.as_of)).order_by(col(Balance.as_of))
        ).all()
    assert rows == [(1_000_000, date(2026, 11, 30)), (990_000, date(2026, 12, 10))]


def transfer(description: str, counterparty_account: str | None) -> BankTransaction:
    return replace(
        tx(date(2026, 11, 28), -10000, description), counterparty_account=counterparty_account
    )


def internal_flags(engine: Engine) -> list[tuple[str, bool]]:
    with Session(engine) as session:
        rows = session.exec(select(Transaction).order_by(col(Transaction.description))).all()
    return [(row.description, row.is_internal_transfer) for row in rows]


def test_transfer_to_another_own_account_is_marked_internal(engine: Engine) -> None:
    provider = FakeBankProvider(
        accounts=[MAIN, SAVINGS],
        transactions={
            "uid-1": [
                transfer("A to savings", "pl00123456789012345678905678"),
                transfer("B to landlord", "PL00999988887777666655554444"),
                transfer("C card payment", None),
            ],
            "uid-2": [],
        },
        balances={
            "uid-1": BankBalance(1_000_000, "PLN", date(2026, 11, 30)),
            "uid-2": BankBalance(500_000, "EUR", date(2026, 11, 30)),
        },
    )
    runner = make_runner(engine, provider, FixedClock(NOW))

    runner.run()

    assert internal_flags(engine) == [
        ("A to savings", True),
        ("B to landlord", False),
        ("C card payment", False),
    ]


def test_transfer_to_own_account_stored_earlier_is_marked_internal(engine: Engine) -> None:
    provider = FakeBankProvider(
        accounts=[MAIN, SAVINGS],
        transactions={"uid-1": [], "uid-2": []},
        balances={
            "uid-1": BankBalance(1_000_000, "PLN", date(2026, 11, 30)),
            "uid-2": BankBalance(500_000, "EUR", date(2026, 11, 30)),
        },
    )
    make_runner(engine, provider, FixedClock(NOW)).run()
    provider.accounts = [MAIN]
    provider.transactions["uid-1"] = [transfer("A to savings", "PL00123456789012345678905678")]
    runner = make_runner(engine, provider, FixedClock(LATER))

    runner.run()

    assert internal_flags(engine) == [("A to savings", True)]
