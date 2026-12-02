from collections.abc import Callable
from typing import Annotated

import typer

from finsync import __version__
from finsync.config import Settings, get_settings
from finsync.secrets import EmptySecretError, KeyringSecretStore, SecretName, Secrets, SecretStore


def build_app(
    store: SecretStore,
    settings_factory: Callable[[], Settings] = get_settings,
) -> typer.Typer:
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

    return app


app = build_app(KeyringSecretStore())
