from datetime import UTC, date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

LOCAL_TIMEZONE = ZoneInfo("Europe/Warsaw")


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class NaiveMomentError(ValueError):
    def __init__(self) -> None:
        super().__init__("Moment must be timezone-aware.")


def local_date(moment: datetime) -> date:
    if moment.tzinfo is None:
        raise NaiveMomentError
    return moment.astimezone(LOCAL_TIMEZONE).date()
