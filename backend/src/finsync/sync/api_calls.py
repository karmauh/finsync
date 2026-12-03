from sqlalchemy import Engine
from sqlmodel import Session

from finsync.clock import Clock
from finsync.db.models import ApiCall


class ApiCallRecorder:
    def __init__(self, engine: Engine, clock: Clock) -> None:
        self._engine = engine
        self._clock = clock
        self._account_id: int | None = None
        self._answered = 0

    def __call__(self, endpoint: str, status_code: int | None) -> None:
        with Session(self._engine) as session:
            session.add(
                ApiCall(
                    account_id=self._account_id,
                    endpoint=endpoint,
                    called_at=self._clock.now(),
                    status_code=status_code,
                )
            )
            session.commit()
        if status_code is not None:
            self._answered += 1

    def start(self, account_id: int) -> None:
        self._account_id = account_id
        self._answered = 0

    def finish(self) -> int:
        self._account_id = None
        return self._answered
