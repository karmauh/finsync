import sqlite3
from contextlib import closing
from datetime import UTC
from pathlib import Path

from finsync.clock import Clock

DEFAULT_KEEP = 14
BACKUP_PREFIX = "finsync-"
BACKUP_SUFFIX = ".db"


class InvalidKeepError(ValueError):
    def __init__(self, keep: int) -> None:
        super().__init__(f"keep must be at least 1, got {keep}.")


def backup_database(
    database_path: Path, backup_dir: Path, clock: Clock, keep: int = DEFAULT_KEEP
) -> Path:
    if keep < 1:
        raise InvalidKeepError(keep)
    if not database_path.is_file():
        raise FileNotFoundError(f"Database not found: {database_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = clock.now().astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = backup_dir / f"{BACKUP_PREFIX}{stamp}{BACKUP_SUFFIX}"
    with (
        closing(sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(target)) as destination,
    ):
        source.backup(destination)
    backups = sorted(backup_dir.glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}"))
    for stale in backups[:-keep]:
        stale.unlink()
    return target
