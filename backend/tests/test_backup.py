import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from finsync.db.backup import InvalidKeepError, backup_database
from tests.fakes import FixedClock

NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "finsync.db"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE t (v TEXT)")
        connection.execute("INSERT INTO t VALUES ('kept')")
    return path


@pytest.fixture
def backup_dir(tmp_path: Path) -> Path:
    return tmp_path / "backups"


def read_value(path: Path) -> str:
    with closing(sqlite3.connect(path)) as connection, connection:
        value: str = connection.execute("SELECT v FROM t").fetchone()[0]
    return value


def test_backup_is_written_with_utc_timestamp_name_and_same_content(
    source: Path, backup_dir: Path
) -> None:
    result = backup_database(source, backup_dir, FixedClock(NOW))

    assert result == backup_dir / "finsync-20261130T120000Z.db"
    assert read_value(result) == "kept"


def test_backup_name_uses_utc_even_for_local_time_clock(source: Path, backup_dir: Path) -> None:
    clock = FixedClock(datetime(2026, 11, 30, 13, 0, 0, tzinfo=timezone(timedelta(hours=1))))

    result = backup_database(source, backup_dir, clock)

    assert result.name == "finsync-20261130T120000Z.db"


def test_backups_beyond_keep_limit_are_removed_oldest_first(source: Path, backup_dir: Path) -> None:
    backup_dir.mkdir()
    for day in range(1, 4):
        (backup_dir / f"finsync-202611{day:02d}T000000Z.db").write_bytes(b"old")

    backup_database(source, backup_dir, FixedClock(NOW), keep=3)

    assert sorted(p.name for p in backup_dir.iterdir()) == [
        "finsync-20261102T000000Z.db",
        "finsync-20261103T000000Z.db",
        "finsync-20261130T120000Z.db",
    ]


def test_backups_within_keep_limit_are_all_kept(source: Path, backup_dir: Path) -> None:
    backup_dir.mkdir()
    (backup_dir / "finsync-20261101T000000Z.db").write_bytes(b"old")

    backup_database(source, backup_dir, FixedClock(NOW), keep=2)

    assert sorted(p.name for p in backup_dir.iterdir()) == [
        "finsync-20261101T000000Z.db",
        "finsync-20261130T120000Z.db",
    ]


def test_keep_of_one_leaves_only_newest_backup(source: Path, backup_dir: Path) -> None:
    backup_dir.mkdir()
    (backup_dir / "finsync-20261101T000000Z.db").write_bytes(b"old")

    backup_database(source, backup_dir, FixedClock(NOW), keep=1)

    assert [p.name for p in backup_dir.iterdir()] == ["finsync-20261130T120000Z.db"]


def test_unrelated_files_in_backup_dir_are_never_removed(source: Path, backup_dir: Path) -> None:
    backup_dir.mkdir()
    (backup_dir / "notes.txt").write_text("mine")
    (backup_dir / "finsync-20261101T000000Z.db").write_bytes(b"old")

    backup_database(source, backup_dir, FixedClock(NOW), keep=1)

    assert sorted(p.name for p in backup_dir.iterdir()) == [
        "finsync-20261130T120000Z.db",
        "notes.txt",
    ]


def test_default_keep_is_fourteen_backups(source: Path, backup_dir: Path) -> None:
    backup_dir.mkdir()
    for day in range(1, 15):
        (backup_dir / f"finsync-202611{day:02d}T000000Z.db").write_bytes(b"old")

    backup_database(source, backup_dir, FixedClock(NOW))

    assert sorted(p.name for p in backup_dir.iterdir())[0] == "finsync-20261102T000000Z.db"
    assert len(list(backup_dir.iterdir())) == 14


@pytest.mark.parametrize("keep", [0, -1])
def test_keep_below_one_is_rejected_without_writing(
    source: Path, backup_dir: Path, keep: int
) -> None:
    with pytest.raises(InvalidKeepError, match=f"keep must be at least 1, got {keep}"):
        backup_database(source, backup_dir, FixedClock(NOW), keep=keep)

    assert not backup_dir.exists()


def test_missing_database_is_rejected_without_writing(tmp_path: Path, backup_dir: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"missing\.db"):
        backup_database(tmp_path / "missing.db", backup_dir, FixedClock(NOW))

    assert not backup_dir.exists()


def test_missing_nested_backup_directory_is_created(source: Path, tmp_path: Path) -> None:
    nested = tmp_path / "a" / "b" / "backups"

    result = backup_database(source, nested, FixedClock(NOW))

    assert result == nested / "finsync-20261130T120000Z.db"
