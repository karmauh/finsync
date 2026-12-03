from datetime import datetime, time, timedelta

from sqlalchemy import Engine
from sqlmodel import Session, col, func, select

from finsync.clock import LOCAL_TIMEZONE, Clock, local_date
from finsync.db.models import SyncRun

DAILY_ACCESS_LIMIT = 4


class InvalidDailyLimitError(ValueError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"Daily access limit must be at least 1, got {limit}.")


class BudgetExhaustedError(Exception):
    def __init__(self, account_label: str, limit: int) -> None:
        super().__init__(
            f"Daily limit of {limit} bank accesses reached for {account_label}. Try again tomorrow."
        )


class AccessBudget:
    def __init__(self, engine: Engine, clock: Clock, daily_limit: int = DAILY_ACCESS_LIMIT) -> None:
        if daily_limit < 1:
            raise InvalidDailyLimitError(daily_limit)
        self._engine = engine
        self._clock = clock
        self._daily_limit = daily_limit

    def used(self, account_id: int) -> int:
        today = local_date(self._clock.now())
        day_start = datetime.combine(today, time(), LOCAL_TIMEZONE)
        next_day_start = datetime.combine(today + timedelta(days=1), time(), LOCAL_TIMEZONE)
        with Session(self._engine) as session:
            return session.exec(
                select(func.count())
                .select_from(SyncRun)
                .where(
                    col(SyncRun.account_id) == account_id,
                    col(SyncRun.api_calls) > 0,
                    col(SyncRun.started_at) >= day_start,
                    col(SyncRun.started_at) < next_day_start,
                )
            ).one()

    def remaining(self, account_id: int) -> int:
        return max(0, self._daily_limit - self.used(account_id))

    def ensure_available(self, account_id: int, account_label: str) -> None:
        if self.remaining(account_id) == 0:
            raise BudgetExhaustedError(account_label, self._daily_limit)
