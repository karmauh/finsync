import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
import typer
from sqlalchemy import Engine
from sqlmodel import Session, col, select
from typer.testing import CliRunner

from finsync.cli import build_app, new_http_client, new_state
from finsync.config import Settings
from finsync.db.models import ApiCall, Balance, Consent, ConsentStatus, SyncRun
from finsync.db.session import init_db
from finsync.providers.enable_banking.redirect import RedirectTimeoutError
from finsync.secrets import SecretName
from tests.fakes import FixedClock, InMemorySecretStore

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
REDIRECT_URL = "http://localhost:8765/callback"
AUTH_URL = "https://bank.example/auth?id=auth-1"
GOOD_REDIRECT = f"{REDIRECT_URL}?code=code-1&state=state-1"
IBAN = "PL00123456789012345678901234"
STORED_SESSION = (
    '{"session_id":"sess-1","accounts":[{"uid":"uid-1","iban":"PL00123456789012345678901234",'
    '"name":"Konto 360","currency":"PLN"}]}'
)
MILLENNIUM = {"name": "Bank Millennium", "country": "PL", "maximum_consent_validity": 15552000}
SESSION = {
    "session_id": "sess-1",
    "access": {"valid_until": "2027-05-30T10:00:00+00:00"},
    "accounts": [
        {"uid": "uid-1", "account_id": {"iban": IBAN}, "currency": "PLN", "details": "Konto 360"}
    ],
}
TRANSACTIONS = {
    "transactions": [
        {
            "entry_reference": "REF-1",
            "transaction_amount": {"currency": "PLN", "amount": "45.99"},
            "credit_debit_indicator": "DBIT",
            "status": "BOOK",
            "booking_date": "2026-11-29",
            "remittance_information": ["Biedronka"],
        }
    ],
    "continuation_key": None,
}
BALANCES = {
    "balances": [
        {
            "balance_amount": {"currency": "PLN", "amount": "1234.56"},
            "balance_type": "CLBD",
            "reference_date": "2026-11-30",
        }
    ]
}
NOT_CONFIGURED = (
    "Error: Enable Banking is not configured. Set EB_APP_ID and EB_PRIVATE_KEY_PATH in .env.\n"
)


def ok(payload: object) -> httpx.Response:
    return httpx.Response(200, json=payload)


def connect_responses() -> list[httpx.Response]:
    return [
        ok({"aspsps": [MILLENNIUM]}),
        ok({"url": AUTH_URL, "authorization_id": "auth-1"}),
        ok(SESSION),
        ok(TRANSACTIONS),
        ok(BALANCES),
    ]


@dataclass
class Bank:
    responses: list[httpx.Response]
    requests: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        return self.responses.pop(0)


@dataclass
class Receiver:
    redirect: str | Exception = GOOD_REDIRECT
    calls: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, url: str, redirect_url: str) -> str:
        self.calls.append((url, redirect_url))
        if isinstance(self.redirect, Exception):
            raise self.redirect
        return self.redirect


@dataclass
class Harness:
    bank: Bank
    receiver: Receiver
    store: InMemorySecretStore
    key_path: Path
    db_path: Path

    def backup(self) -> Path:
        return self.db_path.parent / "backups" / "finsync-20261201T100000Z.db"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def harness(tmp_path: Path, db_path: Path, eb_private_key_pem: bytes) -> Harness:
    key_path = tmp_path / "eb.pem"
    key_path.write_bytes(eb_private_key_pem)
    return Harness(
        bank=Bank([]),
        receiver=Receiver(),
        store=InMemorySecretStore({SecretName.IBAN_HASH_SALT: "test-salt"}),
        key_path=key_path,
        db_path=db_path,
    )


def make_app(
    harness: Harness,
    app_id: str | None = "app-1",
    key_path: Path | None = None,
    redirect_url: str = REDIRECT_URL,
) -> typer.Typer:
    settings = Settings(
        database_path=harness.db_path,
        demo_mode=False,
        eb_app_id=app_id,
        eb_private_key_path=key_path or harness.key_path,
        eb_redirect_url=redirect_url,
    )
    return build_app(
        harness.store,
        settings_factory=lambda: settings,
        clock=FixedClock(NOW),
        http_factory=lambda: httpx.Client(transport=httpx.MockTransport(harness.bank)),
        redirect_receiver=harness.receiver,
        state_factory=lambda: "state-1",
    )


def add_consent(engine: Engine, valid_until: datetime) -> None:
    with Session(engine) as session:
        session.add(
            Consent(
                provider="enable_banking",
                session_id="sess-1",
                aspsp_name="Bank Millennium",
                valid_until=valid_until,
                status=ConsentStatus.ACTIVE,
                created_at=NOW,
            )
        )
        session.commit()


def test_connect_authorizes_in_browser_stores_session_and_syncs(
    runner: CliRunner, harness: Harness
) -> None:
    harness.bank.responses = connect_responses()
    app = make_app(harness)

    result = runner.invoke(app, ["connect"])

    assert (
        result.exit_code,
        result.stdout,
        harness.receiver.calls,
        harness.store.values.get(SecretName.EB_SESSION),
    ) == (
        0,
        "Opening the bank authorization page in your browser.\n"
        "Connected to Bank Millennium. Consent valid until 2027-05-30.\n"
        "****1234 PLN: fetched 1, new 1\n"
        f"Backup: {harness.backup()}\n",
        [(AUTH_URL, REDIRECT_URL)],
        STORED_SESSION,
    )


def test_connect_manual_prints_url_and_reads_pasted_redirect(
    runner: CliRunner, harness: Harness
) -> None:
    harness.bank.responses = connect_responses()
    app = make_app(harness)

    result = runner.invoke(app, ["connect", "--manual"], input=f"{GOOD_REDIRECT}\n")

    assert (result.exit_code, result.stdout, harness.receiver.calls) == (
        0,
        "Open this URL in your browser:\n"
        f"{AUTH_URL}\n"
        f"Paste the full redirect URL: {GOOD_REDIRECT}\n"
        "Connected to Bank Millennium. Consent valid until 2027-05-30.\n"
        "****1234 PLN: fetched 1, new 1\n"
        f"Backup: {harness.backup()}\n",
        [],
    )


def test_connect_without_app_id_fails_before_contacting_bank(
    runner: CliRunner, harness: Harness
) -> None:
    app = make_app(harness, app_id=None)

    result = runner.invoke(app, ["connect"])

    assert (result.exit_code, result.stderr, harness.bank.requests) == (1, NOT_CONFIGURED, [])


def test_connect_with_missing_private_key_file_fails(
    runner: CliRunner, harness: Harness, tmp_path: Path
) -> None:
    missing = tmp_path / "missing.pem"
    app = make_app(harness, key_path=missing)

    result = runner.invoke(app, ["connect"])

    assert (result.exit_code, result.stderr, harness.bank.requests) == (
        1,
        f"Error: Private key not found at {missing}.\n",
        [],
    )


def test_connect_reports_state_mismatch_and_stores_no_session(
    runner: CliRunner, harness: Harness
) -> None:
    harness.bank.responses = connect_responses()
    harness.receiver.redirect = f"{REDIRECT_URL}?code=code-1&state=forged"
    app = make_app(harness)

    result = runner.invoke(app, ["connect"])

    assert (result.exit_code, result.stderr, SecretName.EB_SESSION in harness.store.values) == (
        1,
        "Error: Authorization response state does not match the request.\n",
        False,
    )


def test_connect_reports_unknown_bank(runner: CliRunner, harness: Harness) -> None:
    harness.bank.responses = [ok({"aspsps": []})]
    app = make_app(harness)

    result = runner.invoke(app, ["connect"])

    assert (result.exit_code, result.stderr) == (
        1,
        "Error: Bank 'Bank Millennium' (PL) is not available in Enable Banking.\n",
    )


def test_connect_reports_redirect_timeout(runner: CliRunner, harness: Harness) -> None:
    harness.bank.responses = connect_responses()
    harness.receiver.redirect = RedirectTimeoutError(300)
    app = make_app(harness)

    result = runner.invoke(app, ["connect"])

    assert (result.exit_code, result.stderr) == (
        1,
        "Error: No authorization response received within 300 seconds.\n",
    )


def test_sync_uses_stored_session_and_records_api_calls(
    runner: CliRunner, harness: Harness, engine: Engine
) -> None:
    harness.store.values[SecretName.EB_SESSION] = STORED_SESSION
    harness.bank.responses = [ok(TRANSACTIONS), ok(BALANCES)]
    app = make_app(harness)

    result = runner.invoke(app, ["sync"])

    with Session(engine) as session:
        calls = session.exec(select(ApiCall).order_by(col(ApiCall.id))).all()
        runs = session.exec(select(SyncRun)).all()
    assert (
        result.exit_code,
        result.stdout,
        harness.bank.requests,
        [(c.endpoint, c.status_code) for c in calls],
        [r.api_calls for r in runs],
    ) == (
        0,
        f"****1234 PLN: fetched 1, new 1\nBackup: {harness.backup()}\n",
        [("GET", "/accounts/uid-1/transactions"), ("GET", "/accounts/uid-1/balances")],
        [("GET /accounts/uid-1/transactions", 200), ("GET /accounts/uid-1/balances", 200)],
        [2],
    )


def test_sync_stops_at_daily_access_limit_and_fetches_balance_once(
    runner: CliRunner, harness: Harness
) -> None:
    harness.store.values[SecretName.EB_SESSION] = STORED_SESSION
    harness.bank.responses = [
        ok(TRANSACTIONS),
        ok(BALANCES),
        ok(TRANSACTIONS),
        ok(TRANSACTIONS),
        ok(TRANSACTIONS),
    ]
    app = make_app(harness)
    for _ in range(4):
        runner.invoke(app, ["sync"])

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stdout, len(harness.bank.requests)) == (
        1,
        "****1234 PLN: error: Daily limit of 4 bank accesses reached for ****1234. "
        "Try again tomorrow.\n",
        5,
    )


def test_sync_without_bank_session_asks_to_connect(runner: CliRunner, harness: Harness) -> None:
    app = make_app(harness)

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stderr, harness.bank.requests) == (
        1,
        "Error: No bank session found. Run 'finsync connect' first.\n",
        [],
    )


def test_sync_with_invalid_bank_session_asks_to_reconnect(
    runner: CliRunner, harness: Harness
) -> None:
    harness.store.values[SecretName.EB_SESSION] = "not json"
    app = make_app(harness)

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stderr) == (
        1,
        "Error: Stored bank session is invalid. Run 'finsync connect' again.\n",
    )


def test_consent_status_requires_database(runner: CliRunner, harness: Harness) -> None:
    app = make_app(harness)

    result = runner.invoke(app, ["consent-status"])

    assert (result.exit_code, result.stderr) == (
        1,
        f"Error: Database not found at {harness.db_path}. Run 'finsync init-db' first.\n",
    )


def test_consent_status_without_consent_asks_to_connect(
    runner: CliRunner, harness: Harness, engine: Engine
) -> None:
    init_db(engine)
    app = make_app(harness)

    result = runner.invoke(app, ["consent-status"])

    assert (result.exit_code, result.stdout) == (
        0,
        "No active bank consent. Run 'finsync connect' first.\n",
    )


@pytest.mark.parametrize(
    ("valid_until", "expected"),
    [
        (
            datetime(2027, 5, 30, 10, 0, tzinfo=UTC),
            "Bank Millennium: consent valid until 2027-05-30 (180 days left).\n",
        ),
        (
            datetime(2026, 12, 5, 10, 0, tzinfo=UTC),
            "Bank Millennium: consent valid until 2026-12-05 (4 days left).\n"
            "Consent expires soon. Run 'finsync connect' to renew it.\n",
        ),
        (
            datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
            "Bank Millennium: consent valid until 2026-12-02 (1 day left).\n"
            "Consent expires soon. Run 'finsync connect' to renew it.\n",
        ),
    ],
)
def test_consent_status_shows_remaining_days(
    runner: CliRunner, harness: Harness, engine: Engine, valid_until: datetime, expected: str
) -> None:
    add_consent(engine, valid_until)
    app = make_app(harness)

    result = runner.invoke(app, ["consent-status"])

    assert (result.exit_code, result.stdout) == (0, expected)


def test_consent_status_reports_expired_consent_with_failure(
    runner: CliRunner, harness: Harness, engine: Engine
) -> None:
    add_consent(engine, datetime(2026, 11, 30, 10, 0, tzinfo=UTC))
    app = make_app(harness)

    result = runner.invoke(app, ["consent-status"])

    assert (result.exit_code, result.stdout) == (
        1,
        "Bank Millennium: consent expired on 2026-11-30. Run 'finsync connect' to renew it.\n",
    )


def test_sync_dates_balance_without_reference_date_with_local_today(
    runner: CliRunner, harness: Harness, engine: Engine
) -> None:
    harness.store.values[SecretName.EB_SESSION] = STORED_SESSION
    undated = {
        "balances": [
            {"balance_amount": {"currency": "PLN", "amount": "1234.56"}, "balance_type": "CLBD"}
        ]
    }
    harness.bank.responses = [ok(TRANSACTIONS), ok(undated)]
    app = make_app(harness)

    runner.invoke(app, ["sync"])

    with Session(engine) as session:
        balances = session.exec(select(Balance)).all()
    assert [(b.amount_minor, b.as_of) for b in balances] == [(123456, date(2026, 12, 1))]


def test_new_state_is_a_fresh_random_url_safe_token() -> None:
    first = new_state()

    second = new_state()

    assert (len(first), len(second), first == second, first.isascii()) == (22, 22, False, True)


def test_new_http_client_uses_thirty_second_timeout() -> None:
    client = new_http_client()

    assert client.timeout == httpx.Timeout(30.0)


def test_connect_without_manual_rejects_redirect_url_without_port_before_contacting_bank(
    runner: CliRunner, harness: Harness
) -> None:
    harness.bank.responses = connect_responses()
    app = make_app(harness, redirect_url="https://localhost/")

    result = runner.invoke(app, ["connect"])

    assert (result.exit_code, result.stderr, harness.bank.requests, harness.receiver.calls) == (
        1,
        "Error: Redirect URL must include a host and a port: https://localhost/. "
        "Use 'finsync connect --manual' for this URL.\n",
        [],
        [],
    )


def test_connect_manual_accepts_redirect_url_without_port(
    runner: CliRunner, harness: Harness
) -> None:
    harness.bank.responses = connect_responses()
    app = make_app(harness, redirect_url="https://localhost/")
    pasted = "https://localhost/?state=state-1&code=code-1"

    result = runner.invoke(app, ["connect", "--manual"], input=f"{pasted}\n")

    assert (result.exit_code, result.stdout) == (
        0,
        "Open this URL in your browser:\n"
        f"{AUTH_URL}\n"
        f"Paste the full redirect URL: {pasted}\n"
        "Connected to Bank Millennium. Consent valid until 2027-05-30.\n"
        "****1234 PLN: fetched 1, new 1\n"
        f"Backup: {harness.backup()}\n",
    )


def test_sync_logs_what_the_bank_returned(
    runner: CliRunner, harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    harness.store.values[SecretName.EB_SESSION] = STORED_SESSION
    harness.bank.responses = [ok(TRANSACTIONS), ok(BALANCES)]
    app = make_app(harness)
    logger = logging.getLogger("finsync")
    propagate = logger.propagate
    logger.propagate = False
    logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger="finsync")
    try:
        runner.invoke(app, ["sync"])
    finally:
        logger.removeHandler(caplog.handler)
        logger.propagate = propagate

    assert [r.getMessage() for r in caplog.records if r.name.startswith("finsync")] == [
        "Bank transactions by status: BOOK 1.",
        "Bank balance types: CLBD; using CLBD.",
    ]


def test_sync_with_details_shows_what_the_bank_returned(
    runner: CliRunner, harness: Harness
) -> None:
    harness.store.values[SecretName.EB_SESSION] = STORED_SESSION
    harness.bank.responses = [ok(TRANSACTIONS), ok(BALANCES)]
    app = make_app(harness)

    result = runner.invoke(app, ["sync", "--details"])

    assert (result.exit_code, result.stdout) == (
        0,
        "Bank transactions by status: BOOK 1.\n"
        "Bank balance types: CLBD; using CLBD.\n"
        f"****1234 PLN: fetched 1, new 1\nBackup: {harness.backup()}\n",
    )


def test_scheduled_sync_logs_what_the_bank_returned_without_printing_it(
    runner: CliRunner, harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    harness.store.values[SecretName.EB_SESSION] = STORED_SESSION
    harness.bank.responses = [ok(TRANSACTIONS), ok(BALANCES)]
    settings = Settings(
        database_path=harness.db_path,
        demo_mode=False,
        eb_app_id="app-1",
        eb_private_key_path=harness.key_path,
        eb_redirect_url=REDIRECT_URL,
    )
    app = build_app(
        harness.store,
        settings_factory=lambda: settings,
        clock=FixedClock(NOW),
        http_factory=lambda: httpx.Client(transport=httpx.MockTransport(harness.bank)),
        network_ready=lambda: True,
        notifier=lambda title, message: True,
    )

    result = runner.invoke(app, ["sync", "--scheduled"])

    log = (tmp_path / "Library" / "Logs" / "finsync" / "finsync.log").read_text(encoding="utf-8")
    assert (
        result.exit_code,
        "Bank" in result.stdout,
        "Bank transactions by status: BOOK 1." in log,
        "Bank balance types: CLBD; using CLBD." in log,
    ) == (0, False, True, True)
