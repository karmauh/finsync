from datetime import UTC, datetime

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.db.models import Account, ApiCall
from finsync.sync.api_calls import ApiCallRecorder
from tests.fakes import FixedClock

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def add_account(engine: Engine, iban_hash: str) -> int:
    with Session(engine) as session:
        account = Account(
            provider="enable_banking",
            iban_hash=iban_hash,
            external_uid=f"uid-{iban_hash}",
            name="Main",
            iban_masked="****1234",
            currency="PLN",
            created_at=NOW,
        )
        session.add(account)
        session.commit()
        session.refresh(account)
        assert account.id is not None
        return account.id


def calls(engine: Engine) -> list[tuple[int | None, str, datetime, int | None]]:
    with Session(engine) as session:
        rows = session.exec(select(ApiCall).order_by(col(ApiCall.id))).all()
    return [(r.account_id, r.endpoint, r.called_at, r.status_code) for r in rows]


def test_call_outside_an_account_is_stored_without_account(engine: Engine) -> None:
    recorder = ApiCallRecorder(engine, FixedClock(NOW))

    recorder("GET /aspsps", 200)

    assert calls(engine) == [(None, "GET /aspsps", NOW, 200)]


def test_calls_during_an_account_are_stored_with_that_account(engine: Engine) -> None:
    account_id = add_account(engine, "hash-1")
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    recorder.start(account_id)
    recorder("GET /accounts/uid-1/transactions", 200)

    recorder("GET /accounts/uid-1/balances", None)

    assert calls(engine) == [
        (account_id, "GET /accounts/uid-1/transactions", NOW, 200),
        (account_id, "GET /accounts/uid-1/balances", NOW, None),
    ]


def test_finish_counts_only_calls_that_got_an_http_response(engine: Engine) -> None:
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    recorder.start(add_account(engine, "hash-1"))
    recorder("GET /accounts/uid-1/transactions", 200)
    recorder("GET /accounts/uid-1/transactions", None)
    recorder("GET /accounts/uid-1/balances", 429)

    result = recorder.finish()

    assert result == 2


def test_call_after_finish_is_no_longer_linked_to_the_account(engine: Engine) -> None:
    account_id = add_account(engine, "hash-1")
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    recorder.start(account_id)
    recorder("GET /accounts/uid-1/transactions", 200)
    recorder.finish()

    recorder("GET /aspsps", 200)

    assert calls(engine) == [
        (account_id, "GET /accounts/uid-1/transactions", NOW, 200),
        (None, "GET /aspsps", NOW, 200),
    ]


def test_count_starts_from_zero_for_each_account(engine: Engine) -> None:
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    recorder.start(add_account(engine, "hash-1"))
    recorder("GET /accounts/uid-1/transactions", 200)
    recorder("GET /accounts/uid-1/balances", 200)
    recorder.finish()
    recorder.start(add_account(engine, "hash-2"))
    recorder("GET /accounts/uid-2/transactions", 200)

    result = recorder.finish()

    assert result == 1


def test_finish_without_calls_returns_zero(engine: Engine) -> None:
    recorder = ApiCallRecorder(engine, FixedClock(NOW))
    recorder.start(add_account(engine, "hash-1"))

    result = recorder.finish()

    assert result == 0


def test_finish_without_start_returns_zero(engine: Engine) -> None:
    recorder = ApiCallRecorder(engine, FixedClock(NOW))

    result = recorder.finish()

    assert result == 0
