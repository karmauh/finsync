import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from finsync.clock import local_date


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 7, 14, 21, 59, 59, tzinfo=UTC), date(2026, 7, 14)),
        (datetime(2026, 7, 14, 22, 0, 0, tzinfo=UTC), date(2026, 7, 15)),
        (datetime(2026, 7, 14, 22, 0, 1, tzinfo=UTC), date(2026, 7, 15)),
        (datetime(2026, 1, 14, 22, 59, 59, tzinfo=UTC), date(2026, 1, 14)),
        (datetime(2026, 1, 14, 23, 0, 0, tzinfo=UTC), date(2026, 1, 15)),
        (datetime(2026, 10, 31, 23, 30, 0, tzinfo=UTC), date(2026, 11, 1)),
    ],
)
def test_local_date_uses_warsaw_day_boundaries_in_summer_and_winter(
    moment: datetime, expected: date
) -> None:
    result = local_date(moment)

    assert result == expected


def test_local_date_converts_from_other_offsets() -> None:
    moment = datetime(2026, 7, 15, 1, 30, tzinfo=timezone(timedelta(hours=5)))

    result = local_date(moment)

    assert result == date(2026, 7, 14)


def test_local_date_rejects_naive_datetime() -> None:
    moment = datetime(2026, 7, 14, 12, 0)

    with pytest.raises(ValueError, match=r"^Moment must be timezone-aware\.$"):
        local_date(moment)


@pytest.fixture
def auckland_process_timezone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("auckland_process_timezone")
def test_local_date_ignores_process_timezone() -> None:
    moment = datetime(2026, 7, 14, 13, 0, tzinfo=UTC)

    result = local_date(moment)

    assert result == date(2026, 7, 14)
