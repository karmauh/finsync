import logging
import plistlib
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import typer
from sqlalchemy import Engine
from sqlmodel import Session
from typer.testing import CliRunner

from finsync.cli import build_app
from finsync.config import Settings
from finsync.db.models import Consent, ConsentStatus
from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from finsync.schedule.logs import LOGGER_NAME
from tests.fakes import FakeBankProvider, FixedClock, InMemorySecretStore

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
LABEL = "com.karmauh.finsync.sync"
SERVICE = f"gui/501/{LABEL}"
EXECUTABLE = Path("/opt/finsync/backend/.venv/bin/python3")
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} ", re.MULTILINE)
MAIN = BankAccount(
    external_uid="uid-1",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Main",
    currency="PLN",
)
NOT_CONFIGURED = "Enable Banking is not configured. Set EB_APP_ID and EB_PRIVATE_KEY_PATH in .env."
RENEW = "Run 'finsync connect' to renew it."


def make_provider() -> FakeBankProvider:
    return FakeBankProvider(
        accounts=[MAIN],
        transactions={
            "uid-1": [
                BankTransaction(None, date(2026, 12, 2), None, -4599, "PLN", "Biedronka", None)
            ]
        },
        balances={"uid-1": BankBalance(1_000_000, "PLN", date(2026, 12, 2))},
    )


@dataclass
class Launchctl:
    codes: dict[str, int] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> int:
        self.calls.append(list(args))
        return self.codes.get(args[1], 0)


@dataclass
class Notifier:
    shown: bool = True
    calls: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, title: str, message: str) -> bool:
        self.calls.append((title, message))
        return self.shown


@dataclass
class Network:
    available: bool = True
    calls: int = 0

    def __call__(self) -> bool:
        self.calls += 1
        return self.available


@dataclass
class Harness:
    db_path: Path
    home: Path
    launchctl: Launchctl = field(default_factory=Launchctl)
    notifier: Notifier = field(default_factory=Notifier)
    network: Network = field(default_factory=Network)
    provider: FakeBankProvider = field(default_factory=make_provider)

    @property
    def plist_path(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    @property
    def log_dir(self) -> Path:
        return self.home / "Library" / "Logs" / "finsync"

    @property
    def backup(self) -> Path:
        return self.db_path.parent / "backups" / "finsync-20261203T080000Z.db"

    def log(self) -> str:
        return TIMESTAMP.sub("", (self.log_dir / "finsync.log").read_text(encoding="utf-8"))

    def app(self, demo_mode: bool = True) -> typer.Typer:
        settings = Settings(database_path=self.db_path, demo_mode=demo_mode)
        provider = self.provider
        return build_app(
            InMemorySecretStore(),
            settings_factory=lambda: settings,
            clock=FixedClock(NOW),
            provider_factory=(lambda _s, _c: provider) if demo_mode else None,
            launchctl=self.launchctl,
            user_id=lambda: 501,
            executable=lambda: EXECUTABLE,
            network_ready=self.network,
            notifier=self.notifier,
        )


def expected_plist(log_dir: Path) -> dict[str, object]:
    return {
        "Label": LABEL,
        "ProgramArguments": ["/opt/finsync/backend/.venv/bin/finsync", "sync", "--scheduled"],
        "WorkingDirectory": "/opt/finsync/backend",
        "StartCalendarInterval": [{"Hour": 9, "Minute": 0}, {"Hour": 22, "Minute": 0}],
        "StandardOutPath": f"{log_dir}/launchd.out.log",
        "StandardErrorPath": f"{log_dir}/launchd.err.log",
        "RunAtLoad": False,
        "ProcessType": "Background",
    }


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


@pytest.fixture(autouse=True)
def reset_logger() -> Iterator[None]:
    yield
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def harness(db_path: Path, home_dir: Path) -> Harness:
    return Harness(db_path=db_path, home=home_dir)


def test_schedule_group_without_subcommand_shows_its_help(
    runner: CliRunner, harness: Harness
) -> None:
    result = runner.invoke(harness.app(), ["schedule"])

    assert result.exit_code == 2
    assert "Manage the background sync schedule." in [
        line.strip() for line in result.output.splitlines()
    ]
    assert (
        "install" in result.output,
        "uninstall" in result.output,
        "status" in result.output,
    ) == (True, True, True)


def test_install_writes_plist_and_bootstraps_agent(runner: CliRunner, harness: Harness) -> None:
    harness.launchctl.codes = {"bootout": 113}

    result = runner.invoke(harness.app(), ["schedule", "install"])

    assert (
        result.exit_code,
        result.stdout,
        harness.launchctl.calls,
        plistlib.loads(harness.plist_path.read_bytes()),
        harness.log_dir.is_dir(),
    ) == (
        0,
        f"Installed {LABEL}: daily at 09:00, 22:00.\n"
        f"Plist: {harness.plist_path}\n"
        f"Logs: {harness.log_dir}\n",
        [
            ["/bin/launchctl", "bootout", SERVICE],
            ["/bin/launchctl", "bootstrap", "gui/501", str(harness.plist_path)],
        ],
        expected_plist(harness.log_dir),
        True,
    )


def test_install_replaces_previously_loaded_agent(runner: CliRunner, harness: Harness) -> None:
    harness.plist_path.parent.mkdir(parents=True)
    harness.plist_path.write_bytes(b"old")

    result = runner.invoke(harness.app(), ["schedule", "install"])

    assert (
        result.exit_code,
        harness.launchctl.calls,
        plistlib.loads(harness.plist_path.read_bytes()),
    ) == (
        0,
        [
            ["/bin/launchctl", "bootout", SERVICE],
            ["/bin/launchctl", "bootstrap", "gui/501", str(harness.plist_path)],
        ],
        expected_plist(harness.log_dir),
    )


def test_install_with_failed_bootstrap_reports_error_and_removes_plist(
    runner: CliRunner, harness: Harness
) -> None:
    harness.launchctl.codes = {"bootout": 113, "bootstrap": 5}

    result = runner.invoke(harness.app(), ["schedule", "install"])

    assert (result.exit_code, result.stderr, harness.plist_path.exists()) == (
        1,
        "Error: launchctl bootstrap failed with exit code 5.\n",
        False,
    )


@pytest.mark.parametrize("bootout_code", [0, 113])
def test_uninstall_unloads_agent_and_removes_plist(
    runner: CliRunner, harness: Harness, bootout_code: int
) -> None:
    harness.plist_path.parent.mkdir(parents=True)
    harness.plist_path.write_bytes(b"plist")
    harness.launchctl.codes = {"bootout": bootout_code}

    result = runner.invoke(harness.app(), ["schedule", "uninstall"])

    assert (
        result.exit_code,
        result.stdout,
        harness.launchctl.calls,
        harness.plist_path.exists(),
    ) == (0, f"Removed {LABEL}.\n", [["/bin/launchctl", "bootout", SERVICE]], False)


@pytest.mark.parametrize(
    ("bootout_code", "message"),
    [(0, f"Removed {LABEL}.\n"), (113, f"{LABEL} is not installed.\n")],
)
def test_uninstall_without_plist_reports_whether_agent_was_loaded(
    runner: CliRunner, harness: Harness, bootout_code: int, message: str
) -> None:
    harness.launchctl.codes = {"bootout": bootout_code}

    result = runner.invoke(harness.app(), ["schedule", "uninstall"])

    assert (result.exit_code, result.stdout, harness.launchctl.calls) == (
        0,
        message,
        [["/bin/launchctl", "bootout", SERVICE]],
    )


def test_status_of_installed_and_loaded_agent(runner: CliRunner, harness: Harness) -> None:
    harness.plist_path.parent.mkdir(parents=True)
    harness.plist_path.write_bytes(b"plist")

    result = runner.invoke(harness.app(), ["schedule", "status"])

    assert (result.exit_code, result.stdout, harness.launchctl.calls) == (
        0,
        f"{LABEL} is installed and loaded. Runs daily at 09:00, 22:00.\nLogs: {harness.log_dir}\n",
        [["/bin/launchctl", "print", SERVICE]],
    )


def test_status_without_agent_suggests_install(runner: CliRunner, harness: Harness) -> None:
    harness.launchctl.codes = {"print": 113}

    result = runner.invoke(harness.app(), ["schedule", "status"])

    assert (result.exit_code, result.stdout) == (
        0,
        f"{LABEL} is not installed. Run 'finsync schedule install'.\n",
    )


def test_status_of_plist_that_is_not_loaded_fails(runner: CliRunner, harness: Harness) -> None:
    harness.plist_path.parent.mkdir(parents=True)
    harness.plist_path.write_bytes(b"plist")
    harness.launchctl.codes = {"print": 113}

    result = runner.invoke(harness.app(), ["schedule", "status"])

    assert (result.exit_code, result.stderr) == (
        1,
        f"Error: {LABEL} is installed but not loaded. Run 'finsync schedule install' again.\n",
    )


def test_status_of_loaded_agent_without_plist_fails(runner: CliRunner, harness: Harness) -> None:
    result = runner.invoke(harness.app(), ["schedule", "status"])

    assert (result.exit_code, result.stderr) == (
        1,
        f"Error: {LABEL} is loaded but its plist is missing. "
        "Run 'finsync schedule install' again.\n",
    )


def test_scheduled_sync_waits_for_network_and_logs_progress(
    runner: CliRunner, harness: Harness
) -> None:
    result = runner.invoke(harness.app(), ["sync", "--scheduled"])

    assert (
        result.exit_code,
        result.stdout,
        harness.network.calls,
        harness.notifier.calls,
        harness.log(),
    ) == (
        0,
        f"****1234 PLN: fetched 1, new 1\nBackup: {harness.backup}\n",
        1,
        [],
        "INFO Scheduled sync started.\n"
        "INFO ****1234 PLN: fetched 1, new 1\n"
        f"INFO Backup: {harness.backup}\n"
        "INFO Scheduled sync finished.\n",
    )


def test_scheduled_sync_without_network_skips_bank_and_notifies(
    runner: CliRunner, harness: Harness
) -> None:
    harness.network.available = False

    result = runner.invoke(harness.app(), ["sync", "--scheduled"])

    assert (
        result.exit_code,
        result.stderr,
        harness.provider.requests,
        harness.notifier.calls,
        harness.log(),
    ) == (
        1,
        "Error: Network unavailable after 60 seconds. Sync skipped.\n",
        [],
        [("finsync: sync skipped", "Network unavailable after 60 seconds.")],
        "INFO Scheduled sync started.\n"
        "WARNING Network unavailable after 60 seconds. Sync skipped.\n"
        "INFO Notification: finsync: sync skipped\n",
    )


def test_scheduled_sync_with_account_error_notifies_and_skips_backup(
    runner: CliRunner, harness: Harness
) -> None:
    harness.provider.failing_accounts = {MAIN.iban}

    result = runner.invoke(harness.app(), ["sync", "--scheduled"])

    assert (
        result.exit_code,
        result.stdout,
        harness.notifier.calls,
        harness.log(),
        harness.backup.exists(),
    ) == (
        1,
        "****1234 PLN: error: Consent expired.\n",
        [("finsync: sync failed", "****1234 PLN: Consent expired.")],
        "INFO Scheduled sync started.\n"
        "ERROR ****1234 PLN: error: Consent expired.\n"
        "INFO Notification: finsync: sync failed\n"
        "ERROR Scheduled sync failed.\n",
        False,
    )


def test_scheduled_sync_without_configuration_notifies(runner: CliRunner, harness: Harness) -> None:
    app = harness.app(demo_mode=False)

    result = runner.invoke(app, ["sync", "--scheduled"])

    assert (result.exit_code, result.stderr, harness.notifier.calls, harness.log()) == (
        1,
        f"Error: {NOT_CONFIGURED}\n",
        [("finsync: sync failed", NOT_CONFIGURED)],
        "INFO Scheduled sync started.\n"
        f"ERROR {NOT_CONFIGURED}\n"
        "INFO Notification: finsync: sync failed\n"
        "ERROR Scheduled sync failed.\n",
    )


def test_scheduled_sync_warns_about_consent_expiring_soon(
    runner: CliRunner, harness: Harness, engine: Engine
) -> None:
    add_consent(engine, NOW + timedelta(days=3))

    result = runner.invoke(harness.app(), ["sync", "--scheduled"])

    assert (result.exit_code, harness.notifier.calls, harness.log()) == (
        0,
        [
            (
                "finsync: bank consent expires soon",
                f"Bank Millennium consent expires in 3 days. {RENEW}",
            )
        ],
        "INFO Scheduled sync started.\n"
        "INFO ****1234 PLN: fetched 1, new 1\n"
        f"INFO Backup: {harness.backup}\n"
        "INFO Notification: finsync: bank consent expires soon\n"
        "INFO Scheduled sync finished.\n",
    )


def test_scheduled_sync_logs_notification_that_could_not_be_shown(
    runner: CliRunner, harness: Harness
) -> None:
    harness.provider.failing_accounts = {MAIN.iban}
    harness.notifier.shown = False

    result = runner.invoke(harness.app(), ["sync", "--scheduled"])

    assert (result.exit_code, harness.log()) == (
        1,
        "INFO Scheduled sync started.\n"
        "ERROR ****1234 PLN: error: Consent expired.\n"
        "WARNING Notification could not be shown: finsync: sync failed\n"
        "ERROR Scheduled sync failed.\n",
    )


def test_manual_sync_neither_waits_for_network_nor_logs_nor_notifies(
    runner: CliRunner, harness: Harness
) -> None:
    harness.provider.failing_accounts = {MAIN.iban}

    result = runner.invoke(harness.app(), ["sync"])

    assert (
        result.exit_code,
        harness.network.calls,
        harness.notifier.calls,
        harness.log_dir.exists(),
    ) == (1, 0, [], False)
