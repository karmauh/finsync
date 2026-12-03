import logging
import re
from collections.abc import Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from finsync.schedule.logs import configure_logging


@pytest.fixture(autouse=True)
def reset_logger() -> Iterator[None]:
    yield
    logger = logging.getLogger("finsync")
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def describe(logger: logging.Logger) -> list[tuple[str, int, int, Path]]:
    return [
        (type(h).__name__, h.maxBytes, h.backupCount, Path(h.baseFilename))
        for h in logger.handlers
        if isinstance(h, RotatingFileHandler)
    ]


def test_logger_rotates_five_files_of_one_megabyte(tmp_path: Path) -> None:
    log_dir = tmp_path / "Logs" / "finsync"

    logger = configure_logging(log_dir)

    assert (
        logger.name,
        logger.level,
        logger.propagate,
        len(logger.handlers),
        describe(logger),
    ) == (
        "finsync",
        logging.INFO,
        False,
        1,
        [("RotatingFileHandler", 1_000_000, 4, log_dir / "finsync.log")],
    )


def test_messages_are_written_with_time_and_level(tmp_path: Path) -> None:
    logger = configure_logging(tmp_path)

    logger.info("Sync started")

    text = (tmp_path / "finsync.log").read_text(encoding="utf-8")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} INFO Sync started\n", text), (
        text
    )


def test_configuring_again_replaces_the_previous_handler(tmp_path: Path) -> None:
    configure_logging(tmp_path / "first")

    logger = configure_logging(tmp_path / "second")

    assert describe(logger) == [
        ("RotatingFileHandler", 1_000_000, 4, tmp_path / "second" / "finsync.log")
    ]


def test_full_log_is_rotated_and_old_files_are_dropped(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    logger = configure_logging(log_dir, max_bytes=100, backup_count=2)

    for number in range(20):
        logger.info("Message number %02d with some padding", number)

    assert sorted(p.name for p in log_dir.iterdir()) == [
        "finsync.log",
        "finsync.log.1",
        "finsync.log.2",
    ]


def test_debug_messages_are_not_written(tmp_path: Path) -> None:
    logger = configure_logging(tmp_path)

    logger.debug("Internal detail")

    assert (tmp_path / "finsync.log").read_text(encoding="utf-8") == ""
