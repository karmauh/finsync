import plistlib
from pathlib import Path

import pytest

from finsync.schedule.plist import (
    InvalidSyncTimeError,
    NoSyncTimesError,
    render_plist,
)

PROGRAM = ["/opt/finsync/.venv/bin/finsync", "sync", "--scheduled"]
WORKDIR = Path("/opt/finsync/backend")
LOG_DIR = Path("/Users/demo/Library/Logs/finsync")


def test_plist_runs_scheduled_sync_at_nine_and_ten_pm() -> None:
    result = render_plist(PROGRAM, WORKDIR, LOG_DIR)

    assert plistlib.loads(result, fmt=plistlib.FMT_XML) == {
        "Label": "com.karmauh.finsync.sync",
        "ProgramArguments": PROGRAM,
        "WorkingDirectory": "/opt/finsync/backend",
        "StartCalendarInterval": [{"Hour": 9, "Minute": 0}, {"Hour": 22, "Minute": 0}],
        "StandardOutPath": "/Users/demo/Library/Logs/finsync/launchd.out.log",
        "StandardErrorPath": "/Users/demo/Library/Logs/finsync/launchd.err.log",
        "RunAtLoad": False,
        "ProcessType": "Background",
    }


def test_plist_uses_given_times_in_order() -> None:
    result = render_plist(PROGRAM, WORKDIR, LOG_DIR, times=[(23, 59), (0, 0), (7, 30)])

    assert plistlib.loads(result)["StartCalendarInterval"] == [
        {"Hour": 23, "Minute": 59},
        {"Hour": 0, "Minute": 0},
        {"Hour": 7, "Minute": 30},
    ]


@pytest.mark.parametrize(
    ("time", "shown"),
    [((24, 0), "24:00"), ((-1, 0), "-1:00"), ((12, 60), "12:60"), ((12, -1), "12:-1")],
)
def test_time_outside_the_day_is_rejected(time: tuple[int, int], shown: str) -> None:
    with pytest.raises(
        InvalidSyncTimeError,
        match=rf"^Sync time must be between 00:00 and 23:59, got {shown}\.$",
    ):
        render_plist(PROGRAM, WORKDIR, LOG_DIR, times=[(9, 0), time])


def test_empty_schedule_is_rejected() -> None:
    with pytest.raises(NoSyncTimesError, match=r"^At least one sync time is required\.$"):
        render_plist(PROGRAM, WORKDIR, LOG_DIR, times=[])
