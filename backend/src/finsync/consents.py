from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.clock import Clock, local_date
from finsync.db.models import Consent, ConsentStatus

EXPIRY_WARNING_DAYS = 7


@dataclass(frozen=True)
class ConsentReport:
    aspsp_name: str
    valid_until: datetime
    days_left: int
    expired: bool
    expiring_soon: bool


def consent_report(engine: Engine, clock: Clock) -> ConsentReport | None:
    with Session(engine) as session:
        consent = session.exec(
            select(Consent)
            .where(col(Consent.status) == ConsentStatus.ACTIVE)
            .order_by(col(Consent.created_at).desc())
        ).first()
    if consent is None:
        return None
    now = clock.now()
    days_left = (local_date(consent.valid_until) - local_date(now)).days
    expired = consent.valid_until <= now
    return ConsentReport(
        aspsp_name=consent.aspsp_name,
        valid_until=consent.valid_until,
        days_left=days_left,
        expired=expired,
        expiring_soon=not expired and days_left <= EXPIRY_WARNING_DAYS,
    )
