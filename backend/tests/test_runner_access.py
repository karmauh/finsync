from datetime import UTC, date, datetime

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.db.models import Account, ApiCall, Balance, SyncRun, SyncStatus
from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from finsync.sync.api_calls import ApiCallRecorder
from finsync.sync.budget import AccessBudget
from finsync.sync.runner import AccountSyncResult, SyncResult, SyncRunner
from tests.fakes import FakeBankProvider, FixedClock

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
NEXT_DAY = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SALT = "test-salt"
LIMIT_MESSAGE = "Daily limit of 4 bank accesses reached for ****1234. Try again tomorrow."

MAIN = BankAccount(
    external_uid="uid-1", iban="PL00 1234 5678 9012 3456 7890 1234", name="Main", currency="PLN"
)
SAVINGS = BankAccount(
    external_uid="uid-2", iban="PL00 1234 5678 9012 3456 7890 5678", name="Savings", currency="EUR"
)
PURCHASE = BankTransaction(
    external_id="REF-1",
    booking_date=date(2026, 11, 29),
    value_date=date(2026, 11, 29),
    amount_minor=-4599,
    currency="PLN",
    description="Biedronka",
    counterparty=None,
)


def make_provider() -> FakeBankProvider:
    return FakeBankProvider(
        accounts=[MAIN],
        transactions={"uid-1": [PURCHASE]},
        balances={"uid-1": BankBalance(amount_minor=1_000_000, currency="PLN", as_of=NOW.date())},
    )


def add_two_accounts(provider: FakeBankProvider) -> None:
    provider.accounts.append(SAVINGS)
    provider.transactions["uid-2"] = []
    provider.balances["uid-2"] = BankBalance(amount_minor=5_000, currency="EUR", as_of=NOW.date())


def main_account_id(engine: Engine) -> int:
    with Session(engine) as session:
        [account_id] = session.exec(select(Account.id)).all()
    assert account_id is not None
    return account_id


def record_used_accesses(engine: Engine, account_id: int, count: int) -> None:
    with Session(engine) as session:
        for _ in range(count):
            session.add(
                SyncRun(
                    account_id=account_id,
                    started_at=NOW,
                    finished_at=NOW,
                    status=SyncStatus.SUCCESS,
                    api_calls=2,
                )
            )
        session.commit()


def prepared_account(engine: Engine, provider: FakeBankProvider, used: int) -> int:
    SyncRunner(engine, provider, FixedClock(NOW), SALT).run()
    account_id = main_account_id(engine)
    record_used_accesses(engine, account_id, used)
    provider.requests.clear()
    provider.balance_requests.clear()
    return account_id


def runs(engine: Engine) -> list[tuple[int | None, str, int, int, int, str | None]]:
    with Session(engine) as session:
        rows = session.exec(select(SyncRun).order_by(col(SyncRun.id))).all()
    return [(r.account_id, r.status, r.fetched, r.inserted, r.api_calls, r.error) for r in rows]


def test_exhausted_budget_skips_account_without_contacting_bank(engine: Engine) -> None:
    provider = make_provider()
    prepared_account(engine, provider, used=4)
    runner = SyncRunner(
        engine, provider, FixedClock(NOW), SALT, budget=AccessBudget(engine, FixedClock(NOW))
    )

    result = runner.run()

    assert (result, provider.requests, provider.balance_requests) == (
        SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 0, 0, LIMIT_MESSAGE),)),
        [],
        [],
    )


def test_exhausted_budget_is_logged_as_failed_run_without_api_calls(engine: Engine) -> None:
    provider = make_provider()
    account_id = prepared_account(engine, provider, used=4)
    runner = SyncRunner(
        engine, provider, FixedClock(NOW), SALT, budget=AccessBudget(engine, FixedClock(NOW))
    )

    runner.run()

    assert runs(engine) == [
        (account_id, "success", 1, 1, 0, None),
        *[(account_id, "success", 0, 0, 2, None)] * 4,
        (account_id, "failed", 0, 0, 0, LIMIT_MESSAGE),
    ]


def test_account_with_remaining_access_is_synced(engine: Engine) -> None:
    provider = make_provider()
    prepared_account(engine, provider, used=3)
    runner = SyncRunner(
        engine, provider, FixedClock(NOW), SALT, budget=AccessBudget(engine, FixedClock(NOW))
    )

    result = runner.run()

    assert result == SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 1, 0),))


def test_api_calls_of_an_account_are_counted_in_its_sync_run(engine: Engine) -> None:
    provider = make_provider()
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    provider.call_log = recorder
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, call_recorder=recorder)

    runner.run()

    account_id = main_account_id(engine)
    with Session(engine) as session:
        stored = session.exec(select(ApiCall).order_by(col(ApiCall.id))).all()
    assert (runs(engine), [(c.account_id, c.endpoint, c.status_code) for c in stored]) == (
        [(account_id, "success", 1, 1, 2, None)],
        [
            (account_id, "GET /accounts/uid-1/transactions", 200),
            (account_id, "GET /accounts/uid-1/balances", 200),
        ],
    )


def test_failed_fetch_still_counts_calls_that_reached_the_bank(engine: Engine) -> None:
    provider = make_provider()
    provider.failing_accounts = {MAIN.iban}
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    provider.call_log = recorder
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, call_recorder=recorder)

    runner.run()

    assert runs(engine) == [(main_account_id(engine), "failed", 0, 0, 1, "Consent expired.")]


def test_each_account_run_counts_only_its_own_calls(engine: Engine) -> None:
    provider = make_provider()
    add_two_accounts(provider)
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    provider.call_log = recorder
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, call_recorder=recorder)

    runner.run()

    assert [api_calls for _, _, _, _, api_calls, _ in runs(engine)] == [2, 2]


def test_balance_is_not_fetched_again_on_the_same_day_when_limited(engine: Engine) -> None:
    provider = make_provider()
    SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True).run()
    provider.balances["uid-1"] = BankBalance(amount_minor=1, currency="PLN", as_of=NOW.date())
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True)

    runner.run()

    with Session(engine) as session:
        balances = session.exec(select(Balance)).all()
    assert (provider.balance_requests, [(b.amount_minor, b.as_of) for b in balances]) == (
        ["uid-1"],
        [(1_000_000, NOW.date())],
    )


def test_balance_is_fetched_on_a_new_day_when_limited(engine: Engine) -> None:
    provider = make_provider()
    SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True).run()
    provider.balances["uid-1"] = BankBalance(
        amount_minor=990_000, currency="PLN", as_of=NEXT_DAY.date()
    )
    runner = SyncRunner(engine, provider, FixedClock(NEXT_DAY), SALT, balance_once_per_day=True)

    runner.run()

    with Session(engine) as session:
        balances = session.exec(select(Balance).order_by(col(Balance.as_of))).all()
    assert (provider.balance_requests, [(b.amount_minor, b.as_of) for b in balances]) == (
        ["uid-1", "uid-1"],
        [(1_000_000, NOW.date()), (990_000, NEXT_DAY.date())],
    )


def test_skipped_balance_does_not_fail_the_sync(engine: Engine) -> None:
    provider = make_provider()
    SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True).run()
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True)

    result = runner.run()

    assert result == SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 1, 0),))


def test_balance_of_another_account_does_not_block_a_new_account_balance(
    engine: Engine,
) -> None:
    provider = make_provider()
    SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True).run()
    add_two_accounts(provider)
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True)

    runner.run()

    assert provider.balance_requests == ["uid-1", "uid-2"]


def test_balance_dated_before_today_is_not_fetched_again_on_the_same_day(
    engine: Engine,
) -> None:
    provider = make_provider()
    provider.balances["uid-1"] = BankBalance(
        amount_minor=1_000_000, currency="PLN", as_of=date(2026, 11, 29)
    )
    SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True).run()
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True)

    runner.run()

    assert provider.balance_requests == ["uid-1"]


def test_balance_fetched_at_local_midnight_counts_as_fetched_today(engine: Engine) -> None:
    provider = make_provider()
    local_midnight = datetime(2026, 11, 29, 23, 0, tzinfo=UTC)
    SyncRunner(engine, provider, FixedClock(local_midnight), SALT, balance_once_per_day=True).run()
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True)

    runner.run()

    assert provider.balance_requests == ["uid-1"]


def test_balance_fetched_just_before_local_midnight_is_fetched_again(engine: Engine) -> None:
    provider = make_provider()
    before_midnight = datetime(2026, 11, 29, 22, 59, 59, tzinfo=UTC)
    SyncRunner(engine, provider, FixedClock(before_midnight), SALT, balance_once_per_day=True).run()
    runner = SyncRunner(engine, provider, FixedClock(NOW), SALT, balance_once_per_day=True)

    runner.run()

    assert provider.balance_requests == ["uid-1", "uid-1"]
