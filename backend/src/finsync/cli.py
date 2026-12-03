import logging
import os
import secrets
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, NoReturn

import httpx
import typer
from sqlalchemy import Engine
from sqlmodel import Session

from finsync import __version__
from finsync.clock import Clock, SystemClock, local_date
from finsync.config import Settings, get_settings
from finsync.consents import consent_report
from finsync.db.backup import backup_database
from finsync.db.session import init_db, open_engine
from finsync.providers.base import BankAccount, BankProvider, ProviderError
from finsync.providers.demo import DemoProvider
from finsync.providers.enable_banking.client import API_BASE_URL, EnableBankingClient
from finsync.providers.enable_banking.connect import (
    DEFAULT_ASPSP_NAME,
    AuthorizationError,
    connect_bank,
)
from finsync.providers.enable_banking.provider import EnableBankingProvider
from finsync.providers.enable_banking.redirect import (
    InvalidRedirectUrlError,
    RedirectTimeoutError,
    local_server_address,
    receive_redirect_via_browser,
)
from finsync.reports.formatting import format_minor
from finsync.reports.queries import monthly_totals
from finsync.schedule.launchd import (
    LaunchAgent,
    Launchctl,
    LaunchctlError,
    agent_log_dir,
    agent_plist_path,
    project_dir,
    scheduled_command,
)
from finsync.schedule.logs import configure_logging
from finsync.schedule.network import NETWORK_WAIT_SECONDS, tcp_probe, wait_for_network
from finsync.schedule.notify import Alert, alerts, notify
from finsync.schedule.plist import LABEL, describe_times, render_plist
from finsync.schedule.process import run_quietly
from finsync.secrets import (
    EmptySecretError,
    InvalidBankSessionError,
    KeyringSecretStore,
    SecretName,
    Secrets,
    SecretStore,
)
from finsync.sync.api_calls import ApiCallRecorder
from finsync.sync.budget import AccessBudget
from finsync.sync.runner import AccountSyncResult, SyncResult, SyncRunner

ProviderFactory = Callable[[Settings, Clock], BankProvider]
RedirectReceiver = Callable[[str, str], str]
NOT_CONFIGURED = "Enable Banking is not configured. Set EB_APP_ID and EB_PRIVATE_KEY_PATH in .env."
RENEW_HINT = "Run 'finsync connect' to renew it."
HTTP_TIMEOUT_SECONDS = 30.0
HTTPS_PORT = 443


def new_http_client() -> httpx.Client:
    return httpx.Client(timeout=HTTP_TIMEOUT_SECONDS)


def new_state() -> str:
    return secrets.token_urlsafe(16)


def current_executable() -> Path:
    return Path(sys.executable)


def wait_for_bank_api() -> bool:
    host = httpx.URL(API_BASE_URL).host
    return wait_for_network(lambda: tcp_probe(host, HTTPS_PORT))


class CommandError(Exception):
    pass


def build_app(
    store: SecretStore,
    settings_factory: Callable[[], Settings] = get_settings,
    clock: Clock | None = None,
    provider_factory: ProviderFactory | None = None,
    http_factory: Callable[[], httpx.Client] = new_http_client,
    redirect_receiver: RedirectReceiver | None = None,
    state_factory: Callable[[], str] = new_state,
    launchctl: Launchctl = run_quietly,
    user_id: Callable[[], int] = os.getuid,
    executable: Callable[[], Path] = current_executable,
    network_ready: Callable[[], bool] = wait_for_bank_api,
    notifier: Callable[[str, str], bool] = notify,
) -> typer.Typer:
    active_clock = clock or SystemClock()
    vault = Secrets(store)
    app = typer.Typer(help="Personal expense tracker.", no_args_is_help=True)
    secret_app = typer.Typer(
        help="Manage secrets stored in the macOS Keychain.", no_args_is_help=True
    )
    app.add_typer(secret_app, name="secret")
    schedule_app = typer.Typer(help="Manage the background sync schedule.", no_args_is_help=True)
    app.add_typer(schedule_app, name="schedule")

    def launch_agent() -> LaunchAgent:
        return LaunchAgent(agent_plist_path(Path.home()), user_id(), launchctl)

    @schedule_app.command("install", help="Install and load the launchd agent.")
    def schedule_install() -> None:
        log_dir = agent_log_dir(Path.home())
        program = executable()
        content = render_plist(scheduled_command(program), project_dir(program), log_dir)
        agent = launch_agent()
        try:
            agent.install(content)
        except LaunchctlError as error:
            _fail(str(error))
        log_dir.mkdir(parents=True, exist_ok=True)
        typer.echo(f"Installed {LABEL}: daily at {describe_times()}.")
        typer.echo(f"Plist: {agent.plist_path}")
        typer.echo(f"Logs: {log_dir}")

    @schedule_app.command("uninstall", help="Unload and remove the launchd agent.")
    def schedule_uninstall() -> None:
        if launch_agent().uninstall():
            typer.echo(f"Removed {LABEL}.")
        else:
            typer.echo(f"{LABEL} is not installed.")

    @schedule_app.command("status", help="Show whether the launchd agent is installed.")
    def schedule_status() -> None:
        agent = launch_agent()
        loaded = agent.is_loaded()
        installed = agent.plist_path.exists()
        reinstall = "Run 'finsync schedule install' again."
        if installed and not loaded:
            _fail(f"{LABEL} is installed but not loaded. {reinstall}")
        if loaded and not installed:
            _fail(f"{LABEL} is loaded but its plist is missing. {reinstall}")
        if not installed:
            typer.echo(f"{LABEL} is not installed. Run 'finsync schedule install'.")
            return
        typer.echo(f"{LABEL} is installed and loaded. Runs daily at {describe_times()}.")
        typer.echo(f"Logs: {agent_log_dir(Path.home())}")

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

    def run_bank_sync(
        engine: Engine, app_id: str, private_key: bytes, accounts: Sequence[BankAccount]
    ) -> SyncResult:
        recorder = ApiCallRecorder(engine, active_clock)
        client = EnableBankingClient(
            http=http_factory(),
            app_id=app_id,
            private_key_pem=private_key,
            clock=active_clock,
            call_log=recorder,
        )
        provider = EnableBankingProvider(client, accounts, local_date(active_clock.now()))
        runner = SyncRunner(
            engine,
            provider,
            active_clock,
            vault.get_or_create_iban_salt(),
            budget=AccessBudget(engine, active_clock),
            call_recorder=recorder,
            balance_once_per_day=True,
        )
        return runner.run()

    def report_sync(result: SyncResult, settings: Settings) -> None:
        for account in result.accounts:
            typer.echo(_account_line(account))
        if result.error is not None:
            _fail(result.error)
        if not result.ok:
            raise typer.Exit(code=1)
        target = backup_database(settings.database_path, settings.backup_dir, active_clock)
        typer.echo(f"Backup: {target}")

    @app.command(help="Fetch transactions from the bank.")
    def sync(
        scheduled: Annotated[
            bool,
            typer.Option(
                "--scheduled",
                help="Run as the background job: wait for network, log and notify.",
            ),
        ] = False,
    ) -> None:
        settings = settings_factory()
        if scheduled:
            run_scheduled_sync(settings)
            return
        try:
            result = collect(settings)
        except CommandError as error:
            _fail(str(error))
        report_sync(result, settings)

    def collect(settings: Settings) -> SyncResult:
        if provider_factory is None and not settings.demo_mode:
            app_id, private_key = _enable_banking_credentials(settings)
            try:
                session = vault.load_bank_session()
            except InvalidBankSessionError as error:
                raise CommandError(str(error)) from error
            if session is None:
                raise CommandError("No bank session found. Run 'finsync connect' first.")
            with open_engine(settings.database_path) as engine:
                init_db(engine)
                return run_bank_sync(engine, app_id, private_key, session.accounts)
        provider = (provider_factory or _default_provider)(settings, active_clock)
        with open_engine(settings.database_path) as engine:
            init_db(engine)
            runner = SyncRunner(engine, provider, active_clock, vault.get_or_create_iban_salt())
            return runner.run()

    def deliver(logger: logging.Logger, found: Sequence[Alert]) -> None:
        for alert in found:
            if notifier(alert.title, alert.message):
                logger.info("Notification: %s", alert.title)
            else:
                logger.warning("Notification could not be shown: %s", alert.title)

    def run_scheduled_sync(settings: Settings) -> None:
        logger = configure_logging(agent_log_dir(Path.home()))
        logger.info("Scheduled sync started.")
        if not network_ready():
            unavailable = f"Network unavailable after {NETWORK_WAIT_SECONDS:.0f} seconds."
            logger.warning("%s Sync skipped.", unavailable)
            deliver(logger, [Alert("finsync: sync skipped", unavailable)])
            _fail(f"{unavailable} Sync skipped.")
        try:
            result = collect(settings)
        except CommandError as error:
            result = SyncResult(accounts=(), error=str(error))
        for account in result.accounts:
            line = _account_line(account)
            typer.echo(line)
            logger.log(logging.INFO if account.error is None else logging.ERROR, line)
        if result.error is not None:
            typer.echo(f"Error: {result.error}", err=True)
            logger.error(result.error)
        if result.ok:
            target = backup_database(settings.database_path, settings.backup_dir, active_clock)
            typer.echo(f"Backup: {target}")
            logger.info("Backup: %s", target)
        consent = None
        if settings.database_path.is_file():
            with open_engine(settings.database_path) as engine:
                consent = consent_report(engine, active_clock)
        deliver(logger, alerts(consent, result))
        if not result.ok:
            logger.error("Scheduled sync failed.")
            raise typer.Exit(code=1)
        logger.info("Scheduled sync finished.")

    @app.command(help="Connect a bank account through Enable Banking, then sync it.")
    def connect(
        manual: Annotated[
            bool,
            typer.Option("--manual", help="Paste the redirect URL instead of a local server."),
        ] = False,
    ) -> None:
        settings = settings_factory()
        try:
            app_id, private_key = _enable_banking_credentials(settings)
        except CommandError as error:
            _fail(str(error))

        def paste_redirect(url: str) -> str:
            typer.echo("Open this URL in your browser:")
            typer.echo(url)
            pasted: str = typer.prompt("Paste the full redirect URL")
            return pasted

        def browser_redirect(url: str) -> str:
            receiver = redirect_receiver or receive_redirect_via_browser
            return receiver(url, settings.eb_redirect_url)

        if not manual:
            try:
                local_server_address(settings.eb_redirect_url)
            except InvalidRedirectUrlError as error:
                _fail(f"{error}. Use 'finsync connect --manual' for this URL.")
            typer.echo("Opening the bank authorization page in your browser.")
        with open_engine(settings.database_path) as engine:
            init_db(engine)
            client = EnableBankingClient(
                http=http_factory(),
                app_id=app_id,
                private_key_pem=private_key,
                clock=active_clock,
                call_log=ApiCallRecorder(engine, active_clock),
            )
            try:
                connected = connect_bank(
                    client=client,
                    engine=engine,
                    secrets=vault,
                    clock=active_clock,
                    receive_redirect=paste_redirect if manual else browser_redirect,
                    state_factory=state_factory,
                    redirect_url=settings.eb_redirect_url,
                )
            except (AuthorizationError, ProviderError, RedirectTimeoutError) as error:
                _fail(str(error))
            typer.echo(
                f"Connected to {DEFAULT_ASPSP_NAME}. "
                f"Consent valid until {local_date(connected.valid_until)}."
            )
            result = run_bank_sync(engine, app_id, private_key, connected.accounts)
        report_sync(result, settings)

    @app.command("consent-status", help="Show how long the bank consent stays valid.")
    def consent_status() -> None:
        settings = settings_factory()
        _require_database(settings)
        with open_engine(settings.database_path) as engine:
            report = consent_report(engine, active_clock)
        if report is None:
            typer.echo("No active bank consent. Run 'finsync connect' first.")
            return
        until = local_date(report.valid_until)
        if report.expired:
            typer.echo(f"{report.aspsp_name}: consent expired on {until}. {RENEW_HINT}")
            raise typer.Exit(code=1)
        unit = "day" if report.days_left == 1 else "days"
        typer.echo(
            f"{report.aspsp_name}: consent valid until {until} ({report.days_left} {unit} left)."
        )
        if report.expiring_soon:
            typer.echo(f"Consent expires soon. {RENEW_HINT}")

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
    return DemoProvider(today=local_date(clock.now()))


def _enable_banking_credentials(settings: Settings) -> tuple[str, bytes]:
    if not settings.eb_app_id or settings.eb_private_key_path is None:
        raise CommandError(NOT_CONFIGURED)
    if not settings.eb_private_key_path.is_file():
        raise CommandError(f"Private key not found at {settings.eb_private_key_path}.")
    return settings.eb_app_id, settings.eb_private_key_path.read_bytes()


def _account_line(account: AccountSyncResult) -> str:
    prefix = f"{account.iban_masked} {account.currency}"
    if account.error is None:
        return f"{prefix}: fetched {account.fetched}, new {account.inserted}"
    return f"{prefix}: error: {account.error}"


def _require_database(settings: Settings) -> None:
    if not settings.database_path.is_file():
        _fail(f"Database not found at {settings.database_path}. Run 'finsync init-db' first.")


def _fail(message: str) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


app = build_app(KeyringSecretStore())
