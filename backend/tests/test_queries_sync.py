from datetime import UTC, datetime

from sqlalchemy import Engine
from sqlmodel import Session

from finsync.consents import ConsentReport
from finsync.db.models import Consent, ConsentStatus, SyncRun, SyncStatus
from finsync.reports.queries import AccountAccess, LastSync, SyncOverview, sync_overview
from tests.fakes import FixedClock
from tests.query_data import add_account

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def add_run(
    engine: Engine,
    account_id: int,
    started_at: datetime,
    api_calls: int = 1,
    status: SyncStatus = SyncStatus.SUCCESS,
    error: str | None = None,
) -> None:
    with Session(engine) as session:
        session.add(
            SyncRun(
                account_id=account_id,
                started_at=started_at,
                finished_at=started_at.replace(minute=5),
                status=status,
                fetched=10,
                inserted=3,
                api_calls=api_calls,
                error=error,
            )
        )
        session.commit()


def add_accounts(engine: Engine, *names: str) -> None:
    with Session(engine) as session:
        for name in names:
            add_account(session, name)
        session.commit()


def add_consent(engine: Engine) -> None:
    with Session(engine) as session:
        session.add(
            Consent(
                provider="enable_banking",
                session_id="session-1",
                aspsp_name="Bank",
                valid_until=datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
                status=ConsentStatus.ACTIVE,
                created_at=datetime(2026, 9, 14, 12, 0, tzinfo=UTC),
            )
        )
        session.commit()


def test_sync_overview_of_empty_database_has_no_data(engine: Engine) -> None:
    result = sync_overview(engine, FixedClock(NOW))

    assert result == SyncOverview(last_sync=None, consent=None, accesses=[])


def test_sync_overview_reports_last_run_consent_and_accesses_per_account(engine: Engine) -> None:
    add_accounts(engine, "Main", "Savings")
    add_consent(engine)
    add_run(engine, 1, datetime(2026, 12, 2, 20, 0, tzinfo=UTC))
    add_run(engine, 1, datetime(2026, 12, 3, 6, 0, tzinfo=UTC))
    add_run(
        engine,
        2,
        datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
        api_calls=0,
        status=SyncStatus.FAILED,
        error="Network unavailable",
    )
    add_run(engine, 1, datetime(2026, 12, 3, 8, 0, tzinfo=UTC))

    result = sync_overview(engine, FixedClock(NOW))

    assert result == SyncOverview(
        last_sync=LastSync(
            started_at=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
            finished_at=datetime(2026, 12, 3, 10, 5, tzinfo=UTC),
            status=SyncStatus.FAILED,
            fetched=10,
            inserted=3,
            error="Network unavailable",
        ),
        consent=ConsentReport(
            aspsp_name="Bank",
            valid_until=datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
            days_left=10,
            expired=False,
            expiring_soon=False,
        ),
        accesses=[
            AccountAccess(account_id=1, name="Main", used=2, remaining=2),
            AccountAccess(account_id=2, name="Savings", used=0, remaining=4),
        ],
    )


def test_sync_overview_uses_given_daily_limit(engine: Engine) -> None:
    add_accounts(engine, "Main")
    add_run(engine, 1, datetime(2026, 12, 3, 6, 0, tzinfo=UTC))
    add_run(engine, 1, datetime(2026, 12, 3, 7, 0, tzinfo=UTC))

    result = sync_overview(engine, FixedClock(NOW), daily_limit=2)

    assert result.accesses == [AccountAccess(account_id=1, name="Main", used=2, remaining=0)]


def test_sync_overview_prefers_later_run_when_start_times_are_equal(engine: Engine) -> None:
    add_accounts(engine, "Main")
    add_run(engine, 1, datetime(2026, 12, 3, 6, 0, tzinfo=UTC), error="First")
    add_run(engine, 1, datetime(2026, 12, 3, 6, 0, tzinfo=UTC), error="Second")

    result = sync_overview(engine, FixedClock(NOW))

    assert result.last_sync == LastSync(
        started_at=datetime(2026, 12, 3, 6, 0, tzinfo=UTC),
        finished_at=datetime(2026, 12, 3, 6, 5, tzinfo=UTC),
        status=SyncStatus.SUCCESS,
        fetched=10,
        inserted=3,
        error="Second",
    )
