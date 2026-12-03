import socket
import time
from collections.abc import Callable

NETWORK_WAIT_SECONDS = 60.0
PROBE_INTERVAL_SECONDS = 2.0


def tcp_probe(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_network(
    probe: Callable[[], bool],
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    timeout: float = NETWORK_WAIT_SECONDS,
    interval: float = PROBE_INTERVAL_SECONDS,
) -> bool:
    start = monotonic()
    while True:
        if probe():
            return True
        remaining = timeout - (monotonic() - start)
        if remaining <= 0:
            return False
        sleep(min(interval, remaining))
