from pathlib import Path

import pytest

from finsync.config import DATA_DIR, Settings


def test_defaults_keep_database_outside_repository() -> None:
    settings = Settings()
    assert settings.demo_mode is True
    assert settings.database_path == DATA_DIR / "finsync.db"
    assert settings.backup_dir == DATA_DIR / "backups"
    assert settings.eb_app_id is None


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "x.db"))
    monkeypatch.setenv("EB_APP_ID", "app-123")
    settings = Settings()
    assert settings.demo_mode is False
    assert settings.database_path == tmp_path / "x.db"
    assert settings.eb_app_id == "app-123"


def test_tilde_is_expanded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EB_PRIVATE_KEY_PATH", "~/keys/eb.pem")
    settings = Settings()
    assert settings.eb_private_key_path == Path.home() / "keys" / "eb.pem"


def test_env_file_in_repository_root_is_read(isolated_env: Path) -> None:
    (isolated_env.parent / ".env").write_text("EB_APP_ID=from-root\n", encoding="utf-8")
    assert Settings().eb_app_id == "from-root"


def test_local_env_file_takes_precedence(isolated_env: Path) -> None:
    (isolated_env.parent / ".env").write_text("EB_APP_ID=from-root\n", encoding="utf-8")
    (isolated_env / ".env").write_text("EB_APP_ID=from-backend\n", encoding="utf-8")
    assert Settings().eb_app_id == "from-backend"
