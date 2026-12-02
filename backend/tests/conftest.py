from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from finsync.db.session import create_db_engine, init_db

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


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "finsync.db"


@pytest.fixture
def make_engine() -> Iterator[Callable[[Path], Engine]]:
    created: list[Engine] = []

    def factory(path: Path) -> Engine:
        db_engine = create_db_engine(path)
        created.append(db_engine)
        return db_engine

    yield factory
    for db_engine in created:
        db_engine.dispose()


@pytest.fixture
def engine(db_path: Path, make_engine: Callable[[Path], Engine]) -> Engine:
    db_engine = make_engine(db_path)
    init_db(db_engine)
    return db_engine
