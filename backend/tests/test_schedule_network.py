import socket
from collections.abc import Iterator
from types import TracebackType
from typing import Self

import pytest

from finsync.schedule.network import tcp_probe, wait_for_network


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Probe:
    def __init__(self, answers: list[bool]) -> None:
        self.answers = answers
        self.calls = 0

    def __call__(self) -> bool:
        self.calls += 1
        return self.answers.pop(0) if self.answers else False


class FakeConnection:
    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


class RecordingConnector:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, int], float | None]] = []

    def __call__(self, address: tuple[str, int], timeout: float | None = None) -> FakeConnection:
        self.calls.append((address, timeout))
        return FakeConnection()


@pytest.fixture
def connector(monkeypatch: pytest.MonkeyPatch) -> RecordingConnector:
    recorder = RecordingConnector()
    monkeypatch.setattr(socket, "create_connection", recorder)
    return recorder


@pytest.fixture
def listening_port() -> Iterator[int]:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield int(server.getsockname()[1])


@pytest.fixture
def closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_probe_succeeds_when_a_server_accepts_connections(listening_port: int) -> None:
    result = tcp_probe("127.0.0.1", listening_port)

    assert result is True


def test_probe_fails_when_nothing_listens(closed_port: int) -> None:
    result = tcp_probe("127.0.0.1", closed_port, timeout=1)

    assert result is False


def test_probe_uses_a_three_second_timeout_by_default(connector: RecordingConnector) -> None:
    result = tcp_probe("api.example.test", 443)

    assert (result, connector.calls) == (True, [(("api.example.test", 443), 3.0)])


def test_probe_passes_the_given_timeout(connector: RecordingConnector) -> None:
    result = tcp_probe("api.example.test", 8443, timeout=0.5)

    assert (result, connector.calls) == (True, [(("api.example.test", 8443), 0.5)])


def test_available_network_is_reported_without_waiting() -> None:
    clock = FakeTime()
    probe = Probe([True])

    result = wait_for_network(probe, sleep=clock.sleep, monotonic=clock.monotonic)

    assert (result, clock.sleeps, probe.calls) == (True, [], 1)


def test_network_appearing_later_is_detected_after_retries() -> None:
    clock = FakeTime()
    probe = Probe([False, False, True])

    result = wait_for_network(probe, sleep=clock.sleep, monotonic=clock.monotonic)

    assert (result, clock.sleeps, probe.calls) == (True, [2.0, 2.0], 3)


def test_missing_network_gives_up_after_the_timeout() -> None:
    clock = FakeTime()
    probe = Probe([])

    result = wait_for_network(
        probe, sleep=clock.sleep, monotonic=clock.monotonic, timeout=6, interval=2
    )

    assert (result, clock.sleeps, probe.calls) == (False, [2.0, 2.0, 2.0], 4)


def test_last_wait_is_shortened_to_the_remaining_time() -> None:
    clock = FakeTime()
    probe = Probe([])

    result = wait_for_network(
        probe, sleep=clock.sleep, monotonic=clock.monotonic, timeout=5, interval=2
    )

    assert (result, clock.sleeps, probe.calls) == (False, [2.0, 2.0, 1.0], 4)


def test_default_wait_lasts_sixty_seconds_in_two_second_steps() -> None:
    clock = FakeTime()
    probe = Probe([])

    result = wait_for_network(probe, sleep=clock.sleep, monotonic=clock.monotonic)

    assert (result, clock.sleeps, probe.calls) == (False, [2.0] * 30, 31)
