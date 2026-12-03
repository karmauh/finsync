from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from finsync.schedule.plist import LABEL

LAUNCHCTL = "/bin/launchctl"
Launchctl = Callable[[Sequence[str]], int]


class LaunchctlError(RuntimeError):
    def __init__(self, action: str, code: int) -> None:
        super().__init__(f"launchctl {action} failed with exit code {code}.")


def agent_plist_path(home: Path) -> Path:
    return home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def agent_log_dir(home: Path) -> Path:
    return home / "Library" / "Logs" / "finsync"


def scheduled_command(executable: Path) -> list[str]:
    return [str(executable.with_name("finsync")), "sync", "--scheduled"]


def project_dir(executable: Path) -> Path:
    return executable.parents[2]


@dataclass(frozen=True)
class LaunchAgent:
    plist_path: Path
    uid: int
    launchctl: Launchctl

    @property
    def domain(self) -> str:
        return f"gui/{self.uid}"

    @property
    def service(self) -> str:
        return f"{self.domain}/{LABEL}"

    def install(self, content: bytes) -> None:
        self.plist_path.parent.mkdir(parents=True, exist_ok=True)
        self._call("bootout", self.service)
        self.plist_path.write_bytes(content)
        code = self._call("bootstrap", self.domain, str(self.plist_path))
        if code != 0:
            self.plist_path.unlink()
            raise LaunchctlError("bootstrap", code)

    def uninstall(self) -> bool:
        unloaded = self._call("bootout", self.service) == 0
        installed = self.plist_path.exists()
        self.plist_path.unlink(missing_ok=True)
        return unloaded or installed

    def is_loaded(self) -> bool:
        return self._call("print", self.service) == 0

    def _call(self, *args: str) -> int:
        return self.launchctl([LAUNCHCTL, *args])
