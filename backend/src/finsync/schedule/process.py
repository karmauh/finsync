import subprocess
from collections.abc import Sequence


def run_quietly(args: Sequence[str]) -> int:
    return subprocess.run(list(args), check=False, capture_output=True).returncode
