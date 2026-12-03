import re
import socket
import threading
from collections.abc import Callable

import httpx
import pytest

from finsync.providers.enable_banking.redirect import (
    InvalidRedirectUrlError,
    RedirectTimeoutError,
    receive_redirect_via_browser,
)

AUTH_URL = "https://bank.example/auth?id=auth-1"
CLOSE_PAGE = "Authorization received. You can close this window."


@pytest.fixture
def port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Browser:
    def __init__(self, paths: list[str], port: int) -> None:
        self.paths = paths
        self.port = port
        self.opened: list[str] = []
        self.responses: list[tuple[int, str]] = []
        self.content_types: list[str | None] = []
        self.thread: threading.Thread | None = None

    def __call__(self, url: str) -> bool:
        self.opened.append(url)
        self.thread = threading.Thread(target=self._visit)
        self.thread.start()
        return True

    def _visit(self) -> None:
        for path in self.paths:
            response = httpx.get(f"http://127.0.0.1:{self.port}{path}", timeout=5)
            self.responses.append((response.status_code, response.text))
            self.content_types.append(response.headers.get("content-type"))

    def join(self) -> None:
        if self.thread is not None:
            self.thread.join(timeout=5)


def receive(browser: Browser, port: int, timeout: float = 5) -> str:
    return receive_redirect_via_browser(
        AUTH_URL,
        f"http://127.0.0.1:{port}/callback",
        open_browser=browser,
        timeout_seconds=timeout,
    )


def test_redirect_is_received_after_opening_the_browser(port: int) -> None:
    browser = Browser(["/callback?code=code-1&state=state-1"], port)

    result = receive(browser, port)

    browser.join()
    assert (result, browser.opened, browser.responses) == (
        f"http://127.0.0.1:{port}/callback?code=code-1&state=state-1",
        [AUTH_URL],
        [(200, CLOSE_PAGE)],
    )


def test_requests_to_other_paths_are_answered_with_not_found(port: int) -> None:
    browser = Browser(["/favicon.ico", "/callback?error=access_denied&state=state-1"], port)

    result = receive(browser, port)

    browser.join()
    assert (result, [status for status, _ in browser.responses]) == (
        f"http://127.0.0.1:{port}/callback?error=access_denied&state=state-1",
        [404, 200],
    )


def test_missing_redirect_times_out(port: int) -> None:
    browser = Browser([], port)
    opener: Callable[[str], object] = browser

    with pytest.raises(
        RedirectTimeoutError, match=r"^No authorization response received within 0\.3 seconds\.$"
    ):
        receive_redirect_via_browser(
            AUTH_URL,
            f"http://127.0.0.1:{port}/callback",
            open_browser=opener,
            timeout_seconds=0.3,
        )


def test_close_page_is_served_as_utf8_text(port: int) -> None:
    browser = Browser(["/callback?code=code-1&state=state-1"], port)

    receive(browser, port)

    browser.join()
    assert browser.content_types == ["text/plain; charset=utf-8"]


def test_redirect_arriving_within_a_short_timeout_is_accepted(port: int) -> None:
    browser = Browser(["/callback?code=code-1&state=state-1"], port)

    result = receive(browser, port, timeout=0.5)

    browser.join()
    assert result == f"http://127.0.0.1:{port}/callback?code=code-1&state=state-1"


@pytest.mark.parametrize("redirect_url", ["http://localhost/callback", "http://:8765/callback"])
def test_redirect_url_without_host_or_port_is_rejected_before_opening_browser(
    port: int, redirect_url: str
) -> None:
    browser = Browser([], port)

    with pytest.raises(
        InvalidRedirectUrlError,
        match=rf"^Redirect URL must include a host and a port: {re.escape(redirect_url)}$",
    ):
        receive_redirect_via_browser(AUTH_URL, redirect_url, open_browser=browser)

    assert browser.opened == []
