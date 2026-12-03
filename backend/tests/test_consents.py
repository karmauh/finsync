from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from finsync.consents import ConsentReport, consent_report
from finsync.db.models import Consent, ConsentStatus
from tests.fakes import FixedClock

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def add_consent(
    engine: Engine,
    valid_until: datetime,
    status: ConsentStatus = ConsentStatus.ACTIVE,
    created_at: datetime = NOW,
    aspsp_name: str = "Bank Millennium",
) -> None:
    with Session(engine) as session:
        session.add(
            Consent(
                provider="enable_banking",
                session_id=f"sess-{created_at.isoformat()}-{status}",
                aspsp_name=aspsp_name,
                valid_until=valid_until,
                status=status,
                created_at=created_at,
            )
        )
        session.commit()


def test_no_consent_gives_no_report(engine: Engine) -> None:
    result = consent_report(engine, FixedClock(NOW))

    assert result is None


def test_consent_far_from_expiry_is_reported_without_warning(engine: Engine) -> None:
    add_consent(engine, datetime(2026, 12, 31, 10, 0, tzinfo=UTC))

    result = consent_report(engine, FixedClock(NOW))

    assert result == ConsentReport(
        aspsp_name="Bank Millennium",
        valid_until=datetime(2026, 12, 31, 10, 0, tzinfo=UTC),
        days_left=30,
        expired=False,
        expiring_soon=False,
    )


@pytest.mark.parametrize(
    ("valid_until", "days_left", "expired", "expiring_soon"),
    [
        (datetime(2026, 12, 9, 10, 0, tzinfo=UTC), 8, False, False),
        (datetime(2026, 12, 8, 9, 0, tzinfo=UTC), 7, False, True),
        (datetime(2026, 12, 8, 23, 30, tzinfo=UTC), 8, False, False),
        (datetime(2026, 12, 1, 22, 59, tzinfo=UTC), 0, False, True),
        (datetime(2026, 12, 1, 10, 0, 1, tzinfo=UTC), 0, False, True),
        (datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC), 0, True, False),
        (datetime(2026, 11, 30, 10, 0, tzinfo=UTC), -1, True, False),
    ],
    ids=[
        "eight-days",
        "seven-days",
        "eight-local-days-late-evening-utc",
        "later-today",
        "one-second-left",
        "expires-now",
        "expired-yesterday",
    ],
)
def test_days_left_are_counted_in_warsaw_dates_with_seven_day_warning(
    engine: Engine, valid_until: datetime, days_left: int, expired: bool, expiring_soon: bool
) -> None:
    add_consent(engine, valid_until)

    result = consent_report(engine, FixedClock(NOW))

    assert result == ConsentReport(
        aspsp_name="Bank Millennium",
        valid_until=valid_until,
        days_left=days_left,
        expired=expired,
        expiring_soon=expiring_soon,
    )


def test_only_active_consents_are_reported(engine: Engine) -> None:
    add_consent(engine, datetime(2027, 1, 1, tzinfo=UTC), status=ConsentStatus.REVOKED)
    add_consent(engine, datetime(2027, 2, 1, tzinfo=UTC), status=ConsentStatus.EXPIRED)

    result = consent_report(engine, FixedClock(NOW))

    assert result is None


def test_newest_active_consent_is_reported(engine: Engine) -> None:
    add_consent(
        engine,
        datetime(2027, 3, 1, 10, 0, tzinfo=UTC),
        created_at=datetime(2026, 11, 1, tzinfo=UTC),
        aspsp_name="Older Bank",
    )
    add_consent(
        engine,
        datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
        created_at=datetime(2026, 11, 20, tzinfo=UTC),
    )

    result = consent_report(engine, FixedClock(NOW))

    assert result == ConsentReport(
        aspsp_name="Bank Millennium",
        valid_until=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
        days_left=10,
        expired=False,
        expiring_soon=False,
    )


def test_newest_active_consent_is_chosen_by_creation_time_not_insertion_order(
    engine: Engine,
) -> None:
    add_consent(
        engine,
        datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
        created_at=datetime(2026, 11, 20, tzinfo=UTC),
    )
    add_consent(
        engine,
        datetime(2027, 3, 1, 10, 0, tzinfo=UTC),
        created_at=datetime(2026, 11, 1, tzinfo=UTC),
        aspsp_name="Older Bank",
    )

    result = consent_report(engine, FixedClock(NOW))

    assert result == ConsentReport(
        aspsp_name="Bank Millennium",
        valid_until=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
        days_left=10,
        expired=False,
        expiring_soon=False,
    )
