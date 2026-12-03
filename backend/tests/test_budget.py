from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session, func, select

from finsync.db.models import Account, SyncRun, SyncStatus
from finsync.sync.budget import AccessBudget, BudgetExhaustedError, InvalidDailyLimitError
from tests.fakes import FixedClock

NOW = datetime(2026, 7, 14, 10, 0, tzinfo=UTC)
CREATED = datetime(2026, 7, 1, tzinfo=UTC)


def add_account(engine: Engine, iban_hash: str) -> int:
    with Session(engine) as session:
        account = Account(
            provider="fake",
            iban_hash=iban_hash,
            external_uid=iban_hash,
            name=iban_hash,
            iban_masked="****1234",
            currency="PLN",
            created_at=CREATED,
        )
        session.add(account)
        session.commit()
        session.refresh(account)
        assert account.id is not None
        return account.id


def add_runs(
    engine: Engine,
    account_id: int | None,
    started_at: datetime,
    *,
    times: int = 1,
    api_calls: int = 3,
    status: SyncStatus = SyncStatus.SUCCESS,
) -> None:
    with Session(engine) as session:
        session.add_all(
            [
                SyncRun(
                    account_id=account_id,
                    started_at=started_at,
                    finished_at=started_at,
                    status=status,
                    api_calls=api_calls,
                )
                for _ in range(times)
            ]
        )
        session.commit()


def run_count(engine: Engine) -> int:
    with Session(engine) as session:
        return session.exec(select(func.count()).select_from(SyncRun)).one()


@pytest.fixture
def account_id(engine: Engine) -> int:
    return add_account(engine, "main")


def test_account_without_runs_has_full_budget(engine: Engine, account_id: int) -> None:
    budget = AccessBudget(engine, FixedClock(NOW))

    result = (budget.used(account_id), budget.remaining(account_id))

    assert result == (0, 4)


def test_each_run_that_reached_the_bank_today_uses_one_access(
    engine: Engine, account_id: int
) -> None:
    add_runs(engine, account_id, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), times=3)
    budget = AccessBudget(engine, FixedClock(NOW))

    result = (budget.used(account_id), budget.remaining(account_id))

    assert result == (3, 1)


def test_run_with_many_api_calls_still_uses_one_access(engine: Engine, account_id: int) -> None:
    add_runs(engine, account_id, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), api_calls=12)
    budget = AccessBudget(engine, FixedClock(NOW))

    result = budget.used(account_id)

    assert result == 1


def test_run_without_any_bank_response_uses_no_access(engine: Engine, account_id: int) -> None:
    add_runs(
        engine,
        account_id,
        datetime(2026, 7, 14, 6, 0, tzinfo=UTC),
        api_calls=0,
        status=SyncStatus.FAILED,
    )
    budget = AccessBudget(engine, FixedClock(NOW))

    result = budget.used(account_id)

    assert result == 0


def test_failed_run_that_reached_the_bank_uses_one_access(engine: Engine, account_id: int) -> None:
    add_runs(
        engine,
        account_id,
        datetime(2026, 7, 14, 6, 0, tzinfo=UTC),
        api_calls=1,
        status=SyncStatus.FAILED,
    )
    budget = AccessBudget(engine, FixedClock(NOW))

    result = budget.used(account_id)

    assert result == 1


def test_runs_of_other_accounts_and_account_listing_are_not_counted(
    engine: Engine, account_id: int
) -> None:
    other = add_account(engine, "other")
    add_runs(engine, other, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), times=2)
    add_runs(engine, None, datetime(2026, 7, 14, 6, 0, tzinfo=UTC))
    budget = AccessBudget(engine, FixedClock(NOW))

    result = budget.used(account_id)

    assert result == 0


@pytest.mark.parametrize(
    ("run_at", "now", "expected"),
    [
        (
            datetime(2026, 7, 13, 21, 59, 59, tzinfo=UTC),
            datetime(2026, 7, 14, 10, 0, tzinfo=UTC),
            0,
        ),
        (datetime(2026, 7, 13, 22, 0, 0, tzinfo=UTC), datetime(2026, 7, 14, 10, 0, tzinfo=UTC), 1),
        (
            datetime(2026, 7, 14, 21, 59, 59, tzinfo=UTC),
            datetime(2026, 7, 14, 21, 59, 59, tzinfo=UTC),
            1,
        ),
        (
            datetime(2026, 7, 14, 21, 0, 0, tzinfo=UTC),
            datetime(2026, 7, 14, 22, 0, 0, tzinfo=UTC),
            0,
        ),
        (
            datetime(2026, 1, 14, 22, 59, 59, tzinfo=UTC),
            datetime(2026, 1, 15, 10, 0, tzinfo=UTC),
            0,
        ),
        (datetime(2026, 1, 14, 23, 0, 0, tzinfo=UTC), datetime(2026, 1, 15, 10, 0, tzinfo=UTC), 1),
    ],
    ids=[
        "summer-before-midnight",
        "summer-at-midnight",
        "summer-last-second-of-today",
        "summer-yesterday-after-midnight",
        "winter-before-midnight",
        "winter-at-midnight",
    ],
)
def test_day_is_counted_in_warsaw_time(
    engine: Engine, account_id: int, run_at: datetime, now: datetime, expected: int
) -> None:
    add_runs(engine, account_id, run_at)
    budget = AccessBudget(engine, FixedClock(now))

    result = budget.used(account_id)

    assert result == expected


def test_remaining_budget_never_drops_below_zero(engine: Engine, account_id: int) -> None:
    add_runs(engine, account_id, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), times=5)
    budget = AccessBudget(engine, FixedClock(NOW))

    result = budget.remaining(account_id)

    assert result == 0


def test_access_is_allowed_while_one_use_remains(engine: Engine, account_id: int) -> None:
    add_runs(engine, account_id, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), times=3)
    budget = AccessBudget(engine, FixedClock(NOW))

    budget.ensure_available(account_id, "****1234")

    assert run_count(engine) == 3


def test_access_is_refused_when_daily_limit_is_used_up(engine: Engine, account_id: int) -> None:
    add_runs(engine, account_id, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), times=4)
    budget = AccessBudget(engine, FixedClock(NOW))

    with pytest.raises(
        BudgetExhaustedError,
        match=r"^Daily limit of 4 bank accesses reached for \*\*\*\*1234\. Try again tomorrow\.$",
    ):
        budget.ensure_available(account_id, "****1234")
    assert run_count(engine) == 4


def test_custom_daily_limit_is_respected(engine: Engine, account_id: int) -> None:
    add_runs(engine, account_id, datetime(2026, 7, 14, 6, 0, tzinfo=UTC), times=1)
    budget = AccessBudget(engine, FixedClock(NOW), daily_limit=2)

    result = budget.remaining(account_id)

    assert result == 1


@pytest.mark.parametrize("limit", [0, -1])
def test_daily_limit_below_one_is_rejected(engine: Engine, limit: int) -> None:
    with pytest.raises(
        InvalidDailyLimitError, match=rf"^Daily access limit must be at least 1, got {limit}\.$"
    ):
        AccessBudget(engine, FixedClock(NOW), daily_limit=limit)


@pytest.mark.parametrize(
    "run_at",
    [datetime(2026, 7, 14, 22, 0, 0, tzinfo=UTC), datetime(2026, 7, 15, 12, 0, 0, tzinfo=UTC)],
    ids=["next-local-midnight", "next-local-day"],
)
def test_runs_dated_after_today_are_not_counted(
    engine: Engine, account_id: int, run_at: datetime
) -> None:
    add_runs(engine, account_id, run_at)
    budget = AccessBudget(engine, FixedClock(NOW))

    result = budget.used(account_id)

    assert result == 0


def test_daily_limit_of_one_is_accepted(engine: Engine, account_id: int) -> None:
    budget = AccessBudget(engine, FixedClock(NOW), daily_limit=1)

    result = budget.remaining(account_id)

    assert result == 1
