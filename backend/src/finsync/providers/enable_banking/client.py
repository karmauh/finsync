from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

import httpx

from finsync.clock import Clock
from finsync.providers.base import (
    BankAccount,
    BankBalance,
    BankTransaction,
    ProviderError,
    ProviderUnavailableError,
)
from finsync.providers.enable_banking.auth import make_jwt
from finsync.providers.enable_banking.mapper import (
    BALANCE_TYPE_PREFERENCE,
    map_account,
    map_balance,
    map_transactions,
)

API_BASE_URL = "https://api.enablebanking.com"
DEFAULT_PSU_TYPE = "personal"
EXPIRED_SESSION = "EXPIRED_SESSION"
RATE_LIMIT_EXCEEDED = "ASPSP_RATE_LIMIT_EXCEEDED"
ASPSP_ERROR = "ASPSP_ERROR"
HTTP_TOO_MANY_REQUESTS = 429
HTTP_SERVER_ERROR = 500

CallLog = Callable[[str, int | None], None]


class ConsentExpiredError(ProviderError):
    def __init__(self) -> None:
        super().__init__("Bank consent has expired. Run 'finsync connect' to renew it.")


class RateLimitedError(ProviderError):
    def __init__(self) -> None:
        super().__init__("Bank rate limit exceeded. Try again later.")


class BankUnavailableError(ProviderUnavailableError):
    def __init__(self, detail: str) -> None:
        super().__init__(f"Bank is temporarily unavailable: {detail}")


class NetworkError(ProviderUnavailableError):
    def __init__(self, detail: str) -> None:
        super().__init__(f"Cannot reach Enable Banking: {detail}")


class ApiError(ProviderError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"Enable Banking request failed (HTTP {status_code}): {detail}")


@dataclass(frozen=True)
class Aspsp:
    name: str
    country: str
    maximum_consent_validity: int


@dataclass(frozen=True)
class AuthorizationStart:
    url: str
    authorization_id: str


@dataclass(frozen=True)
class BankSession:
    session_id: str
    valid_until: datetime
    accounts: tuple[BankAccount, ...]


@dataclass(frozen=True)
class SessionStatus:
    status: str
    valid_until: datetime


def _ignore_call(endpoint: str, status_code: int | None) -> None:
    return None


Report = Callable[[str], None]


def _ignore_report(message: str) -> None:
    return None


class EnableBankingClient:
    def __init__(
        self,
        http: httpx.Client,
        app_id: str,
        private_key_pem: bytes,
        clock: Clock,
        call_log: CallLog = _ignore_call,
        base_url: str = API_BASE_URL,
        report: Report = _ignore_report,
    ) -> None:
        self._http = http
        self._app_id = app_id
        self._private_key_pem = private_key_pem
        self._clock = clock
        self._call_log = call_log
        self._base_url = base_url
        self._report = report

    def _request(
        self,
        method: str,
        path: str,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]:
        endpoint = f"{method} {path}"
        token = make_jwt(self._app_id, self._private_key_pem, self._clock.now())
        try:
            response = self._http.request(
                method,
                f"{self._base_url}{path}",
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.TransportError as error:
            self._call_log(endpoint, None)
            raise NetworkError(str(error)) from error
        self._call_log(endpoint, response.status_code)
        if not response.is_success:
            raise _error_for(response)
        return _mapping(response.json())

    def list_aspsps(self, country: str) -> list[Aspsp]:
        data = self._request("GET", "/aspsps", params={"country": country})
        return [
            Aspsp(
                name=str(item.get("name")),
                country=str(item.get("country")),
                maximum_consent_validity=int(str(item.get("maximum_consent_validity"))),
            )
            for item in _mappings(data.get("aspsps"))
        ]

    def start_authorization(
        self,
        aspsp_name: str,
        country: str,
        valid_until: datetime,
        redirect_url: str,
        state: str,
        psu_type: str = DEFAULT_PSU_TYPE,
    ) -> AuthorizationStart:
        data = self._request(
            "POST",
            "/auth",
            body={
                "access": {"valid_until": valid_until.isoformat()},
                "aspsp": {"name": aspsp_name, "country": country},
                "state": state,
                "redirect_url": redirect_url,
                "psu_type": psu_type,
            },
        )
        return AuthorizationStart(
            url=str(data.get("url")), authorization_id=str(data.get("authorization_id"))
        )

    def create_session(self, code: str) -> BankSession:
        data = self._request("POST", "/sessions", body={"code": code})
        return BankSession(
            session_id=str(data.get("session_id")),
            valid_until=_valid_until(data),
            accounts=tuple(map_account(item) for item in _mappings(data.get("accounts"))),
        )

    def get_session(self, session_id: str) -> SessionStatus:
        data = self._request("GET", f"/sessions/{session_id}")
        return SessionStatus(status=str(data.get("status")), valid_until=_valid_until(data))

    def fetch_transactions(
        self, account_uid: str, date_from: date, date_to: date
    ) -> list[BankTransaction]:
        path = f"/accounts/{account_uid}/transactions"
        filters = {
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
        }
        items: list[Mapping[str, object]] = []
        continuation_key: str | None = None
        while True:
            params = (
                filters
                if continuation_key is None
                else {
                    **filters,
                    "continuation_key": continuation_key,
                }
            )
            page = self._request("GET", path, params=params)
            items.extend(_mappings(page.get("transactions")))
            continuation_key = _text(page.get("continuation_key"))
            if continuation_key is None:
                self._report(_status_report(items))
                return map_transactions(items)

    def fetch_balance(self, account_uid: str, today: date) -> BankBalance:
        data = self._request("GET", f"/accounts/{account_uid}/balances")
        balances = _mappings(data.get("balances"))
        self._report(_balance_report(balances))
        return map_balance(balances, today)


def _status_report(items: list[Mapping[str, object]]) -> str:
    counts = Counter(_text(item.get("status")) or "none" for item in items)
    found = ", ".join(f"{status} {counts[status]}" for status in sorted(counts))
    return f"Bank transactions by status: {found or 'none'}."


def _balance_report(balances: list[Mapping[str, object]]) -> str:
    types = sorted({_text(entry.get("balance_type")) or "none" for entry in balances})
    used = next((name for name in BALANCE_TYPE_PREFERENCE if name in types), "none")
    return f"Bank balance types: {', '.join(types) or 'none'}; using {used}."


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _mappings(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _valid_until(data: Mapping[str, object]) -> datetime:
    return datetime.fromisoformat(str(_mapping(data.get("access")).get("valid_until")))


def _error_for(response: httpx.Response) -> ProviderError:
    try:
        body = _mapping(response.json())
    except ValueError:
        body = {}
    status_code = response.status_code
    code = body.get("error")
    detail = _text(body.get("message")) or f"HTTP {status_code}"
    if code == EXPIRED_SESSION:
        return ConsentExpiredError()
    if status_code == HTTP_TOO_MANY_REQUESTS or code == RATE_LIMIT_EXCEEDED:
        return RateLimitedError()
    if code == ASPSP_ERROR or status_code >= HTTP_SERVER_ERROR:
        return BankUnavailableError(detail)
    return ApiError(status_code, detail)
