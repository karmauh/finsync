from collections.abc import Callable
from typing import Annotated, NoReturn

import typer
from sqlmodel import Session

from finsync import __version__
from finsync.clock import Clock, SystemClock, local_date
from finsync.config import Settings, get_settings
from finsync.db.backup import backup_database
from finsync.db.session import init_db, open_engine
from finsync.providers.base import BankProvider
from finsync.providers.demo import DemoProvider
from finsync.reports.formatting import format_minor
from finsync.reports.queries import monthly_totals
from finsync.secrets import EmptySecretError, KeyringSecretStore, SecretName, Secrets, SecretStore
from finsync.sync.runner import SyncRunner

ProviderFactory = Callable[[Settings, Clock], BankProvider]


def build_app(
    store: SecretStore,
    settings_factory: Callable[[], Settings] = get_settings,
    clock: Clock | None = None,
    provider_factory: ProviderFactory | None = None,
) -> typer.Typer:
    active_clock = clock or SystemClock()
    vault = Secrets(store)
    app = typer.Typer(help="Personal expense tracker.", no_args_is_help=True)
    secret_app = typer.Typer(
        help="Manage secrets stored in the macOS Keychain.", no_args_is_help=True
    )
    app.add_typer(secret_app, name="secret")

    @app.command(help="Print the installed version.")
    def version() -> None:
        typer.echo(__version__)

    @app.command(help="Show the active configuration (no secrets).")
    def config() -> None:
        settings = settings_factory()
        typer.echo(f"demo_mode:           {settings.demo_mode}")
        typer.echo(f"database_path:       {settings.database_path}")
        typer.echo(f"backup_dir:          {settings.backup_dir}")
        typer.echo(f"eb_app_id:           {'set' if settings.eb_app_id else 'not set'}")
        typer.echo(f"eb_private_key_path: {settings.eb_private_key_path or 'not set'}")
        typer.echo(f"eb_redirect_url:     {settings.eb_redirect_url}")
        typer.echo(f"llm_model:           {settings.llm_model}")

    @secret_app.command("status", help="Show which secrets are present in the Keychain.")
    def secret_status() -> None:
        for name in SecretName:
            state = "set" if vault.get(name) else "not set"
            typer.echo(f"{name.value}: {state}")

    @secret_app.command(
        "set", help="Store a secret in the Keychain (value is read from a hidden prompt)."
    )
    def secret_set(
        name: Annotated[SecretName, typer.Argument(case_sensitive=False)],
    ) -> None:
        value: str = typer.prompt(f"Value for {name.value}", hide_input=True)
        try:
            vault.set(name, value)
        except EmptySecretError as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from error
        typer.echo(f"{name.value}: stored")

    @secret_app.command("delete", help="Remove a secret from the Keychain.")
    def secret_delete(
        name: Annotated[SecretName, typer.Argument(case_sensitive=False)],
    ) -> None:
        removed = vault.delete(name)
        typer.echo(f"{name.value}: {'deleted' if removed else 'not found'}")

    @app.command("init-db", help="Create or migrate the database.")
    def init_db_command() -> None:
        settings = settings_factory()
        with open_engine(settings.database_path) as engine:
            init_db(engine)
        typer.echo(f"Database ready: {settings.database_path}")

    @app.command(help="Fetch transactions from the bank.")
    def sync() -> None:
        settings = settings_factory()
        provider = (provider_factory or _default_provider)(settings, active_clock)
        with open_engine(settings.database_path) as engine:
            init_db(engine)
            runner = SyncRunner(engine, provider, active_clock, vault.get_or_create_iban_salt())
            result = runner.run()
        for account in result.accounts:
            prefix = f"{account.iban_masked} {account.currency}"
            if account.error is None:
                typer.echo(f"{prefix}: fetched {account.fetched}, new {account.inserted}")
            else:
                typer.echo(f"{prefix}: error: {account.error}")
        if result.error is not None:
            _fail(result.error)
        if not result.ok:
            raise typer.Exit(code=1)
        target = backup_database(settings.database_path, settings.backup_dir, active_clock)
        typer.echo(f"Backup: {target}")

    @app.command(help="Show monthly income and expense totals.")
    def stats() -> None:
        settings = settings_factory()
        _require_database(settings)
        with open_engine(settings.database_path) as engine, Session(engine) as session:
            totals = monthly_totals(session)
        if not totals:
            typer.echo("No transactions.")
            return
        typer.echo(f"{'Month':<8} {'Currency':<8} {'Income':>12} {'Expenses':>12} {'Net':>12}")
        for total in totals:
            typer.echo(
                f"{total.month:<8} {total.currency:<8} "
                f"{format_minor(total.income_minor):>12} "
                f"{format_minor(total.expenses_minor):>12} "
                f"{format_minor(total.net_minor):>12}"
            )

    @app.command(help="Write a backup copy of the database.")
    def backup() -> None:
        settings = settings_factory()
        _require_database(settings)
        target = backup_database(settings.database_path, settings.backup_dir, active_clock)
        typer.echo(f"Backup: {target}")

    return app


def _default_provider(settings: Settings, clock: Clock) -> BankProvider:
    if settings.demo_mode:
        return DemoProvider(today=local_date(clock.now()))
    _fail("Enable Banking provider is not available yet.")


def _require_database(settings: Settings) -> None:
    if not settings.database_path.is_file():
        _fail(f"Database not found at {settings.database_path}. Run 'finsync init-db' first.")


def _fail(message: str) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


app = build_app(KeyringSecretStore())
