from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from finsync.consents import ConsentReport
from finsync.schedule.notify import Alert, alerts, notify
from finsync.sync.runner import AccountSyncResult, SyncResult

OK = SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 3, 1),))
RENEW = "Run 'finsync connect' to renew it."


def consent(days_left: int, expired: bool = False) -> ConsentReport:
    return ConsentReport(
        aspsp_name="Bank Millennium",
        valid_until=datetime(2026, 11, 30, 10, 0, tzinfo=UTC),
        days_left=days_left,
        expired=expired,
        expiring_soon=not expired and days_left <= 7,
    )


class Runner:
    def __init__(self, code: int | Exception = 0) -> None:
        self.code = code
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> int:
        self.calls.append(list(args))
        if isinstance(self.code, Exception):
            raise self.code
        return self.code


def test_successful_sync_with_valid_consent_needs_no_alert() -> None:
    result = alerts(consent(100), OK)

    assert result == []


def test_skipped_sync_without_consent_needs_no_alert() -> None:
    result = alerts(None, None)

    assert result == []


def test_failed_accounts_are_reported_in_one_alert() -> None:
    sync = SyncResult(
        accounts=(
            AccountSyncResult("****1234", "PLN", 0, 0, "Consent expired."),
            AccountSyncResult("****5678", "EUR", 2, 2),
            AccountSyncResult("****9012", "PLN", 0, 0, "Bank is unavailable."),
        )
    )

    result = alerts(None, sync)

    assert result == [
        Alert(
            "finsync: sync failed",
            "****1234 PLN: Consent expired.; ****9012 PLN: Bank is unavailable.",
        )
    ]


def test_failure_before_any_account_is_reported() -> None:
    result = alerts(None, SyncResult(accounts=(), error="Bank is unavailable."))

    assert result == [Alert("finsync: sync failed", "Bank is unavailable.")]


@pytest.mark.parametrize(
    ("days_left", "when"),
    [(7, "in 7 days"), (2, "in 2 days"), (1, "in 1 day"), (0, "today")],
)
def test_consent_expiring_within_a_week_is_announced(days_left: int, when: str) -> None:
    result = alerts(consent(days_left), OK)

    assert result == [
        Alert(
            "finsync: bank consent expires soon",
            f"Bank Millennium consent expires {when}. {RENEW}",
        )
    ]


def test_consent_with_eight_days_left_is_not_announced() -> None:
    result = alerts(consent(8), OK)

    assert result == []


def test_expired_consent_is_announced_with_local_date() -> None:
    result = alerts(consent(-1, expired=True), None)

    assert result == [
        Alert(
            "finsync: bank consent expired",
            f"Bank Millennium consent expired on 2026-11-30. {RENEW}",
        )
    ]


def test_sync_failure_comes_before_consent_warning() -> None:
    sync = SyncResult(accounts=(AccountSyncResult("****1234", "PLN", 0, 0, "Boom."),))

    result = alerts(consent(3), sync)

    assert result == [
        Alert("finsync: sync failed", "****1234 PLN: Boom."),
        Alert(
            "finsync: bank consent expires soon",
            f"Bank Millennium consent expires in 3 days. {RENEW}",
        ),
    ]


def test_notification_is_shown_through_osascript() -> None:
    run = Runner()

    result = notify("finsync: sync failed", "Bank is unavailable.", run=run)

    assert (result, run.calls) == (
        True,
        [
            [
                "/usr/bin/osascript",
                "-e",
                'display notification "Bank is unavailable." with title "finsync: sync failed"',
            ]
        ],
    )


def test_quotes_and_backslashes_are_escaped() -> None:
    run = Runner()

    notify('Say "hi"', 'Path C:\\temp is "busy"', run=run)

    assert run.calls == [
        [
            "/usr/bin/osascript",
            "-e",
            'display notification "Path C:\\\\temp is \\"busy\\"" with title "Say \\"hi\\""',
        ]
    ]


def test_failed_osascript_is_reported_as_not_shown() -> None:
    run = Runner(code=1)

    result = notify("title", "message", run=run)

    assert result is False


def test_missing_osascript_is_reported_as_not_shown() -> None:
    run = Runner(code=FileNotFoundError("osascript"))

    result = notify("title", "message", run=run)

    assert result is False
