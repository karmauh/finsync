import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

DEFAULT_TIMEOUT_SECONDS = 300.0
CLOSE_PAGE = "Authorization received. You can close this window."


class RedirectTimeoutError(Exception):
    def __init__(self, seconds: float) -> None:
        super().__init__(f"No authorization response received within {seconds:g} seconds.")


class InvalidRedirectUrlError(ValueError):
    def __init__(self, url: str) -> None:
        super().__init__(f"Redirect URL must include a host and a port: {url}")


def local_server_address(redirect_url: str) -> tuple[str, int]:
    target = urlsplit(redirect_url)
    if target.hostname is None or target.port is None:
        raise InvalidRedirectUrlError(redirect_url)
    return target.hostname, target.port


def receive_redirect_via_browser(
    authorization_url: str,
    redirect_url: str,
    open_browser: Callable[[str], object] = webbrowser.open,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    address = local_server_address(redirect_url)
    target = urlsplit(redirect_url)
    received: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if urlsplit(self.path).path != target.path:
                self.send_response(404)
                self.end_headers()
                return
            received.append(f"{target.scheme}://{target.netloc}{self.path}")
            body = CLOSE_PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return None

    with HTTPServer(address, Handler) as server:
        open_browser(authorization_url)
        deadline = time.monotonic() + timeout_seconds
        while not received:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RedirectTimeoutError(timeout_seconds)
            server.timeout = remaining
            server.handle_request()
    return received[0]
