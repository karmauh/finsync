from typer.testing import CliRunner

from finsync import __version__
from finsync.cli import app
from finsync.secrets import SecretName, get_secret, set_secret

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_config_does_not_print_app_id() -> None:
    result = runner.invoke(app, ["config"], env={"EB_APP_ID": "app-secret-id"})
    assert result.exit_code == 0
    assert "app-secret-id" not in result.stdout
    assert "eb_app_id:           set" in result.stdout


def test_secret_set_status_delete() -> None:
    result = runner.invoke(app, ["secret", "set", "anthropic_api_key"], input="test-value\n")
    assert result.exit_code == 0
    assert "test-value" not in result.stdout
    assert get_secret(SecretName.ANTHROPIC_API_KEY) == "test-value"

    status = runner.invoke(app, ["secret", "status"])
    assert "anthropic_api_key: set" in status.stdout
    assert "iban_hash_salt: not set" in status.stdout

    deleted = runner.invoke(app, ["secret", "delete", "anthropic_api_key"])
    assert "anthropic_api_key: deleted" in deleted.stdout


def test_secret_delete_missing() -> None:
    set_secret(SecretName.IBAN_HASH_SALT, "x")
    result = runner.invoke(app, ["secret", "delete", "anthropic_api_key"])
    assert "anthropic_api_key: not found" in result.stdout
