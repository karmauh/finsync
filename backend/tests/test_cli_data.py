from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import typer
from sqlalchemy import Engine, inspect
from typer.testing import CliRunner

from finsync.cli import build_app
from finsync.config import Settings
from finsync.providers.base import BankAccount, BankBalance, BankProvider, BankTransaction
from tests.fakes import FakeBankProvider, FixedClock, InMemorySecretStore

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
MAIN = BankAccount(
    external_uid="uid-1",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Main",
    currency="PLN",
)

HEADER = (
    "Month" + " " * 4 + "Currency" + " " * 7 + "Income" + " " * 5 + "Expenses" + " " * 10 + "Net"
)
NOVEMBER_ROW = (
    "2026-11" + " " * 2 + "PLN" + " " * 11 + "8500.00" + " " * 5 + "-2545.99" + " " * 6 + "5954.01"
)


def make_fake_provider() -> FakeBankProvider:
    return FakeBankProvider(
        accounts=[MAIN],
        transactions={
            "uid-1": [
                BankTransaction(None, date(2026, 11, 1), None, -250000, "PLN", "Czynsz", None),
                BankTransaction(
                    None, date(2026, 11, 10), None, 850000, "PLN", "Wynagrodzenie", None
                ),
                BankTransaction(None, date(2026, 11, 20), None, -4599, "PLN", "Biedronka", None),
            ]
        },
        balances={"uid-1": BankBalance(1_000_000, "PLN", date(2026, 11, 30))},
    )


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def make_app(db_path: Path) -> Callable[..., typer.Typer]:
    def factory(provider: BankProvider | None = None, demo_mode: bool = True) -> typer.Typer:
        settings = Settings(database_path=db_path, demo_mode=demo_mode)
        provider_factory = None if provider is None else (lambda _s, _c: provider)
        return build_app(
            InMemorySecretStore(),
            settings_factory=lambda: settings,
            clock=FixedClock(NOW),
            provider_factory=provider_factory,
        )

    return factory


def test_init_db_creates_database_and_reports_path(
    runner: CliRunner,
    make_app: Callable[..., typer.Typer],
    make_engine: Callable[[Path], Engine],
    db_path: Path,
) -> None:
    app = make_app()

    result = runner.invoke(app, ["init-db"])

    assert (result.exit_code, result.stdout) == (0, f"Database ready: {db_path}\n")
    assert "transactions" in inspect(make_engine(db_path)).get_table_names()


def test_sync_reports_each_account_and_writes_backup(
    runner: CliRunner, make_app: Callable[..., typer.Typer], db_path: Path
) -> None:
    app = make_app(make_fake_provider())

    result = runner.invoke(app, ["sync"])

    backup = db_path.parent / "backups" / "finsync-20261130T090000Z.db"
    assert (result.exit_code, result.stdout) == (
        0,
        f"****1234 PLN: fetched 3, new 3\nBackup: {backup}\n",
    )
    assert backup.is_file()


def test_sync_twice_in_demo_mode_creates_no_duplicates(
    runner: CliRunner, make_app: Callable[..., typer.Typer]
) -> None:
    app = make_app()
    runner.invoke(app, ["sync"])

    result = runner.invoke(app, ["sync"])

    assert result.exit_code == 0
    assert result.stdout.count(", new 0\n") == 2


def test_sync_with_account_error_exits_with_failure_and_skips_backup(
    runner: CliRunner, make_app: Callable[..., typer.Typer], db_path: Path
) -> None:
    provider = make_fake_provider()
    provider.failing_accounts = {MAIN.iban}
    app = make_app(provider)

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stdout) == (1, "****1234 PLN: error: Consent expired.\n")
    assert not (db_path.parent / "backups").exists()


def test_sync_with_listing_error_reports_it(
    runner: CliRunner, make_app: Callable[..., typer.Typer]
) -> None:
    provider = make_fake_provider()
    provider.fail_listing = True
    app = make_app(provider)

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stderr) == (1, "Error: Bank is unavailable.\n")


def test_sync_outside_demo_mode_requires_enable_banking_configuration(
    runner: CliRunner, make_app: Callable[..., typer.Typer]
) -> None:
    app = make_app(demo_mode=False)

    result = runner.invoke(app, ["sync"])

    assert (result.exit_code, result.stderr) == (
        1,
        "Error: Enable Banking is not configured. Set EB_APP_ID and EB_PRIVATE_KEY_PATH in .env.\n",
    )


def test_stats_prints_monthly_totals_table(
    runner: CliRunner, make_app: Callable[..., typer.Typer]
) -> None:
    app = make_app(make_fake_provider())
    runner.invoke(app, ["sync"])

    result = runner.invoke(app, ["stats"])

    assert (result.exit_code, result.stdout) == (0, f"{HEADER}\n{NOVEMBER_ROW}\n")


def test_stats_on_empty_database_says_there_are_no_transactions(
    runner: CliRunner, make_app: Callable[..., typer.Typer]
) -> None:
    app = make_app()
    runner.invoke(app, ["init-db"])

    result = runner.invoke(app, ["stats"])

    assert (result.exit_code, result.stdout) == (0, "No transactions.\n")


@pytest.mark.parametrize("command", ["stats", "backup"])
def test_commands_reading_database_fail_when_it_does_not_exist(
    runner: CliRunner, make_app: Callable[..., typer.Typer], db_path: Path, command: str
) -> None:
    app = make_app()

    result = runner.invoke(app, [command])

    assert (result.exit_code, result.stderr) == (
        1,
        f"Error: Database not found at {db_path}. Run 'finsync init-db' first.\n",
    )
    assert not db_path.exists()


def test_backup_command_writes_backup_and_reports_path(
    runner: CliRunner, make_app: Callable[..., typer.Typer], db_path: Path
) -> None:
    app = make_app()
    runner.invoke(app, ["init-db"])

    result = runner.invoke(app, ["backup"])

    backup = db_path.parent / "backups" / "finsync-20261130T090000Z.db"
    assert (result.exit_code, result.stdout) == (0, f"Backup: {backup}\n")
    assert backup.is_file()
