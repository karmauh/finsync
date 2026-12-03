import plistlib
from collections.abc import Sequence
from pathlib import Path

LABEL = "com.karmauh.finsync.sync"
SYNC_TIMES: tuple[tuple[int, int], ...] = ((9, 0), (22, 0))


class InvalidSyncTimeError(ValueError):
    def __init__(self, hour: int, minute: int) -> None:
        super().__init__(f"Sync time must be between 00:00 and 23:59, got {hour:02d}:{minute:02d}.")


class NoSyncTimesError(ValueError):
    def __init__(self) -> None:
        super().__init__("At least one sync time is required.")


def describe_times(times: Sequence[tuple[int, int]] = SYNC_TIMES) -> str:
    return ", ".join(f"{hour:02d}:{minute:02d}" for hour, minute in times)


def render_plist(
    program: Sequence[str],
    working_directory: Path,
    log_dir: Path,
    times: Sequence[tuple[int, int]] = SYNC_TIMES,
) -> bytes:
    if not times:
        raise NoSyncTimesError
    for hour, minute in times:
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise InvalidSyncTimeError(hour, minute)
    job = {
        "Label": LABEL,
        "ProgramArguments": list(program),
        "WorkingDirectory": str(working_directory),
        "StartCalendarInterval": [{"Hour": hour, "Minute": minute} for hour, minute in times],
        "StandardOutPath": str(log_dir / "launchd.out.log"),
        "StandardErrorPath": str(log_dir / "launchd.err.log"),
        "RunAtLoad": False,
        "ProcessType": "Background",
    }
    return plistlib.dumps(job)
