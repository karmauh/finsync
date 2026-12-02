from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection as SQLiteConnection
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, event
from sqlmodel import Session, create_engine

from finsync.db.seed import seed_categories

MIGRATIONS_LOCATION = "finsync.db:migrations"
BUSY_TIMEOUT_MS = 5000


def _apply_pragmas(dbapi_connection: SQLiteConnection, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


@contextmanager
def open_engine(database_path: Path) -> Iterator[Engine]:
    engine = create_db_engine(database_path)
    try:
        yield engine
    finally:
        engine.dispose()


def create_db_engine(database_path: Path) -> Engine:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{database_path}")
    event.listen(engine, "connect", _apply_pragmas)
    return engine


def migrate(engine: Engine) -> None:
    config = Config()
    config.set_main_option("script_location", MIGRATIONS_LOCATION)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def init_db(engine: Engine) -> None:
    migrate(engine)
    with Session(engine) as session:
        seed_categories(session)
        session.commit()
