import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "finsync"
LOG_FILE_NAME = "finsync.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
MAX_LOG_BYTES = 1_000_000
LOG_BACKUP_COUNT = 4


def configure_logging(
    log_dir: Path, max_bytes: int = MAX_LOG_BYTES, backup_count: int = LOG_BACKUP_COUNT
) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(
        log_dir / LOG_FILE_NAME,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
