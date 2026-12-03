from pathlib import Path

import pytest
from typer.testing import CliRunner

from finsync.cli import build_app
from finsync.config import Settings
from finsync.secrets import SecretName
from tests.fakes import InMemorySecretStore


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_running_without_arguments_shows_help_with_commands(runner: CliRunner) -> None:
    app = build_app(InMemorySecretStore())

    result = runner.invoke(app, [])

    assert result.exit_code == 2
    assert "Personal expense tracker." in [line.strip() for line in result.output.splitlines()]
    assert ("version" in result.output, "config" in result.output, "secret" in result.output) == (
        True,
        True,
        True,
    )


def test_secret_group_without_subcommand_shows_its_help(runner: CliRunner) -> None:
    app = build_app(InMemorySecretStore())

    result = runner.invoke(app, ["secret"])

    assert result.exit_code == 2
    assert "Manage secrets stored in the macOS Keychain." in [
        line.strip() for line in result.output.splitlines()
    ]
    assert ("status" in result.output, "set" in result.output, "delete" in result.output) == (
        True,
        True,
        True,
    )


def test_version_prints_package_version(runner: CliRunner) -> None:
    app = build_app(InMemorySecretStore())

    result = runner.invoke(app, ["version"])

    assert (result.exit_code, result.stdout) == (0, "0.1.0\n")


def test_config_prints_all_settings_and_masks_app_id(runner: CliRunner, tmp_path: Path) -> None:
    settings = Settings(
        demo_mode=False,
        database_path=tmp_path / "db" / "finsync.db",
        eb_app_id="app-secret-id",
        eb_private_key_path=tmp_path / "eb.pem",
    )
    app = build_app(InMemorySecretStore(), settings_factory=lambda: settings)

    result = runner.invoke(app, ["config"])

    assert result.exit_code == 0
    assert result.stdout == (
        "demo_mode:           False\n"
        f"database_path:       {tmp_path}/db/finsync.db\n"
        f"backup_dir:          {tmp_path}/db/backups\n"
        "eb_app_id:           set\n"
        f"eb_private_key_path: {tmp_path}/eb.pem\n"
        "eb_redirect_url:     http://localhost:8765/callback\n"
        "llm_model:           claude-haiku-5-5\n"
    )


def test_config_reports_missing_enable_banking_settings(runner: CliRunner, tmp_path: Path) -> None:
    settings = Settings(database_path=tmp_path / "finsync.db")
    app = build_app(InMemorySecretStore(), settings_factory=lambda: settings)

    result = runner.invoke(app, ["config"])

    assert result.stdout.splitlines()[3:5] == [
        "eb_app_id:           not set",
        "eb_private_key_path: not set",
    ]


def test_secret_status_lists_every_secret_without_values(runner: CliRunner) -> None:
    app = build_app(InMemorySecretStore({SecretName.ANTHROPIC_API_KEY: "sk-test"}))

    result = runner.invoke(app, ["secret", "status"])

    assert (result.exit_code, result.stdout) == (
        0,
        "anthropic_api_key: set\niban_hash_salt: not set\neb_session: not set\n",
    )


def test_secret_set_stores_prompted_value_without_echoing_it(runner: CliRunner) -> None:
    store = InMemorySecretStore()
    app = build_app(store)

    result = runner.invoke(app, ["secret", "set", "anthropic_api_key"], input="sk-test\n")

    assert result.exit_code == 0
    assert "sk-test" not in result.output
    assert result.stdout.splitlines()[-1] == "anthropic_api_key: stored"
    assert store.values == {SecretName.ANTHROPIC_API_KEY: "sk-test"}


def test_secret_set_accepts_name_in_any_case(runner: CliRunner) -> None:
    store = InMemorySecretStore()
    app = build_app(store)

    result = runner.invoke(app, ["secret", "set", "ANTHROPIC_API_KEY"], input="sk-test\n")

    assert result.exit_code == 0
    assert store.values == {SecretName.ANTHROPIC_API_KEY: "sk-test"}


def test_secret_set_rejects_blank_value_and_keeps_previous(runner: CliRunner) -> None:
    store = InMemorySecretStore({SecretName.ANTHROPIC_API_KEY: "old"})
    app = build_app(store)

    result = runner.invoke(app, ["secret", "set", "anthropic_api_key"], input="   \n")

    assert result.exit_code == 1
    assert result.stderr == "Error: Secret anthropic_api_key must not be empty.\n"
    assert store.values == {SecretName.ANTHROPIC_API_KEY: "old"}


def test_secret_set_rejects_unknown_secret_name(runner: CliRunner) -> None:
    store = InMemorySecretStore()
    app = build_app(store)

    result = runner.invoke(app, ["secret", "set", "github_token"], input="x\n")

    assert result.exit_code == 2
    assert store.values == {}


def test_secret_delete_removes_existing_secret(runner: CliRunner) -> None:
    store = InMemorySecretStore({SecretName.ANTHROPIC_API_KEY: "sk-test"})
    app = build_app(store)

    result = runner.invoke(app, ["secret", "delete", "anthropic_api_key"])

    assert (result.exit_code, result.stdout) == (0, "anthropic_api_key: deleted\n")
    assert store.values == {}


def test_secret_delete_reports_missing_secret(runner: CliRunner) -> None:
    store = InMemorySecretStore({SecretName.IBAN_HASH_SALT: "salt"})
    app = build_app(store)

    result = runner.invoke(app, ["secret", "delete", "anthropic_api_key"])

    assert (result.exit_code, result.stdout) == (0, "anthropic_api_key: not found\n")
    assert store.values == {SecretName.IBAN_HASH_SALT: "salt"}
