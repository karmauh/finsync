from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlmodel import Session, SQLModel, col, select

from finsync.db.models import Category, SyncRun, SyncStatus, Transaction
from finsync.db.session import init_db

EXPECTED_TABLES = {
    "accounts",
    "alembic_version",
    "api_calls",
    "balances",
    "categories",
    "consents",
    "rules",
    "sync_runs",
    "transactions",
}

EXPECTED_CATEGORIES = [
    "Jedzenie",
    "Restauracje",
    "Transport",
    "Paliwo",
    "Mieszkanie",
    "Rachunki",
    "Subskrypcje",
    "Zdrowie",
    "Zakupy",
    "Rozrywka",
    "Zwierzęta",
    "Przelewy własne",
    "Przychody",
    "Inne",
]


def test_engine_creates_missing_parent_directory(
    tmp_path: Path, make_engine: Callable[[Path], Engine]
) -> None:
    path = tmp_path / "nested" / "dir" / "finsync.db"

    make_engine(path)

    assert path.parent.is_dir()


@pytest.mark.parametrize(
    ("pragma", "expected"),
    [("journal_mode", "wal"), ("busy_timeout", 5000), ("foreign_keys", 1)],
)
def test_every_connection_applies_required_pragmas(
    db_path: Path, make_engine: Callable[[Path], Engine], pragma: str, expected: object
) -> None:
    engine = make_engine(db_path)

    with engine.connect() as connection:
        result = connection.execute(text(f"PRAGMA {pragma}")).scalar()

    assert result == expected


def test_init_db_creates_full_schema(db_path: Path, make_engine: Callable[[Path], Engine]) -> None:
    engine = make_engine(db_path)

    init_db(engine)

    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES


def test_migrations_match_model_definitions(engine: Engine) -> None:
    with engine.connect() as connection:
        result = compare_metadata(MigrationContext.configure(connection), SQLModel.metadata)

    assert result == []


def test_init_db_seeds_default_polish_categories(
    db_path: Path, make_engine: Callable[[Path], Engine]
) -> None:
    engine = make_engine(db_path)

    init_db(engine)

    with Session(engine) as session:
        names = list(session.exec(select(Category.name).order_by(col(Category.id))))
    assert names == EXPECTED_CATEGORIES


def test_init_db_is_idempotent(engine: Engine) -> None:
    init_db(engine)

    with Session(engine) as session:
        names = list(session.exec(select(Category.name).order_by(col(Category.id))))
    assert names == EXPECTED_CATEGORIES


def test_init_db_keeps_user_changes_to_seeded_categories(engine: Engine) -> None:
    with Session(engine) as session:
        food = session.exec(select(Category).where(Category.name == "Jedzenie")).one()
        food.color = "#000000"
        session.add(food)
        session.commit()

    init_db(engine)

    with Session(engine) as session:
        color = session.exec(select(Category.color).where(Category.name == "Jedzenie")).one()
    assert color == "#000000"


def test_foreign_keys_are_enforced(engine: Engine) -> None:
    orphan = Transaction(
        account_id=999,
        dedup_hash="h",
        booking_date=date(2026, 11, 1),
        amount_minor=-100,
        currency="PLN",
        description="x",
        raw_json="{}",
        created_at=datetime(2026, 11, 1, tzinfo=UTC),
    )

    with Session(engine) as session:
        session.add(orphan)
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            session.commit()


def test_timestamps_are_stored_and_returned_in_utc(engine: Engine) -> None:
    warsaw_summer = timezone(timedelta(hours=2))
    run = SyncRun(
        started_at=datetime(2026, 7, 1, 10, 0, tzinfo=warsaw_summer),
        status=SyncStatus.SUCCESS,
    )
    with Session(engine) as session:
        session.add(run)
        session.commit()

    with Session(engine) as session:
        result = session.exec(select(SyncRun.started_at)).one()

    assert (result, result.tzinfo) == (datetime(2026, 7, 1, 8, 0, tzinfo=UTC), UTC)


def test_naive_timestamps_are_rejected(engine: Engine) -> None:
    run = SyncRun(started_at=datetime(2026, 7, 1, 10, 0), status=SyncStatus.SUCCESS)

    with Session(engine) as session:
        session.add(run)
        with pytest.raises(
            StatementError,
            match=(
                r"^\(finsync\.db\.types\.NaiveDatetimeError\) "
                r"Datetime values must be timezone-aware\.\n"
            ),
        ):
            session.commit()
