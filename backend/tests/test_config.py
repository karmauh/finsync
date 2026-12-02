from pathlib import Path

import pytest
from pydantic import ValidationError

from finsync.config import Settings


def test_defaults_put_database_in_user_application_support(home_dir: Path) -> None:
    settings = Settings()

    result = settings.model_dump()

    assert result == {
        "demo_mode": True,
        "database_path": home_dir / "Library/Application Support/finsync/finsync.db",
        "eb_app_id": None,
        "eb_private_key_path": None,
        "eb_redirect_url": "http://localhost:8765/callback",
        "llm_model": "claude-haiku-5-5",
    }


def test_backup_dir_is_sibling_of_database_file(tmp_path: Path) -> None:
    settings = Settings(database_path=tmp_path / "data" / "finsync.db")

    result = settings.backup_dir

    assert result == tmp_path / "data" / "backups"


def test_environment_variables_override_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "custom.db"))
    monkeypatch.setenv("EB_APP_ID", "app-123")
    monkeypatch.setenv("EB_REDIRECT_URL", "http://localhost:9000/cb")
    monkeypatch.setenv("LLM_MODEL", "claude-sonnet-5-5")

    result = Settings()

    assert (result.database_path, result.eb_app_id, result.eb_redirect_url, result.llm_model) == (
        tmp_path / "custom.db",
        "app-123",
        "http://localhost:9000/cb",
        "claude-sonnet-5-5",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("true", True), ("1", True), ("false", False), ("0", False), ("FALSE", False)],
)
def test_demo_mode_parses_boolean_flags(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool
) -> None:
    monkeypatch.setenv("DEMO_MODE", raw)

    result = Settings()

    assert result.demo_mode is expected


@pytest.mark.parametrize("raw", ["maybe", ""])
def test_demo_mode_rejects_non_boolean_value(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("DEMO_MODE", raw)

    with pytest.raises(ValidationError, match="demo_mode"):
        Settings()


@pytest.mark.parametrize(
    ("env_var", "field"),
    [("DATABASE_PATH", "database_path"), ("EB_PRIVATE_KEY_PATH", "eb_private_key_path")],
)
def test_tilde_in_paths_expands_to_home_directory(
    monkeypatch: pytest.MonkeyPatch, home_dir: Path, env_var: str, field: str
) -> None:
    monkeypatch.setenv(env_var, "~/keys/file")

    result = Settings()

    assert getattr(result, field) == home_dir / "keys" / "file"


def test_env_file_in_repository_root_is_read(repo_root: Path) -> None:
    (repo_root / ".env").write_text("EB_APP_ID=from-root\n", encoding="utf-8")

    result = Settings()

    assert result.eb_app_id == "from-root"


def test_env_file_in_backend_directory_overrides_repository_root(
    repo_root: Path, isolated_env: Path
) -> None:
    (repo_root / ".env").write_text("EB_APP_ID=from-root\n", encoding="utf-8")
    (isolated_env / ".env").write_text("EB_APP_ID=from-backend\n", encoding="utf-8")

    result = Settings()

    assert result.eb_app_id == "from-backend"


def test_environment_variable_overrides_env_file(
    repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo_root / ".env").write_text("EB_APP_ID=from-file\n", encoding="utf-8")
    monkeypatch.setenv("EB_APP_ID", "from-env")

    result = Settings()

    assert result.eb_app_id == "from-env"


def test_unknown_keys_in_env_file_are_ignored(repo_root: Path) -> None:
    (repo_root / ".env").write_text("UNRELATED_KEY=1\nEB_APP_ID=app\n", encoding="utf-8")

    result = Settings()

    assert result.eb_app_id == "app"
