from pathlib import Path

import pytest

SETTINGS_ENV_VARS = (
    "DEMO_MODE",
    "DATABASE_PATH",
    "EB_APP_ID",
    "EB_PRIVATE_KEY_PATH",
    "EB_REDIRECT_URL",
    "LLM_MODEL",
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    workdir = tmp_path / "repo" / "backend"
    home.mkdir()
    workdir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(workdir)
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return workdir


@pytest.fixture
def home_dir(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def repo_root(isolated_env: Path) -> Path:
    return isolated_env.parent
