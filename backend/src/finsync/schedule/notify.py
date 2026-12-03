from collections.abc import Callable, Sequence
from dataclasses import dataclass

from finsync.clock import local_date
from finsync.consents import ConsentReport
from finsync.schedule.process import run_quietly
from finsync.sync.runner import SyncResult

OSASCRIPT = "/usr/bin/osascript"
RENEW_HINT = "Run 'finsync connect' to renew it."


@dataclass(frozen=True)
class Alert:
    title: str
    message: str


def _sync_alert(result: SyncResult) -> Alert | None:
    if result.error is not None:
        return Alert("finsync: sync failed", result.error)
    failures = [
        f"{account.iban_masked} {account.currency}: {account.error}"
        for account in result.accounts
        if account.error is not None
    ]
    if failures:
        return Alert("finsync: sync failed", "; ".join(failures))
    return None


def _expiry_phrase(days_left: int) -> str:
    if days_left == 0:
        return "today"
    if days_left == 1:
        return "in 1 day"
    return f"in {days_left} days"


def _consent_alert(consent: ConsentReport) -> Alert | None:
    if consent.expired:
        return Alert(
            "finsync: bank consent expired",
            f"{consent.aspsp_name} consent expired on {local_date(consent.valid_until)}. "
            f"{RENEW_HINT}",
        )
    if consent.expiring_soon:
        return Alert(
            "finsync: bank consent expires soon",
            f"{consent.aspsp_name} consent expires {_expiry_phrase(consent.days_left)}. "
            f"{RENEW_HINT}",
        )
    return None


def alerts(consent: ConsentReport | None, result: SyncResult | None) -> list[Alert]:
    found = [
        _sync_alert(result) if result is not None else None,
        _consent_alert(consent) if consent is not None else None,
    ]
    return [alert for alert in found if alert is not None]


def _quote(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def notify(title: str, message: str, run: Callable[[Sequence[str]], int] = run_quietly) -> bool:
    script = f'display notification "{_quote(message)}" with title "{_quote(title)}"'
    try:
        return run([OSASCRIPT, "-e", script]) == 0
    except OSError:
        return False
