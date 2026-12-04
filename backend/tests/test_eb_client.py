import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Protocol

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from finsync.providers.base import BankAccount, BankBalance, BankTransaction, ProviderError
from finsync.providers.enable_banking.client import (
    ApiError,
    Aspsp,
    AuthorizationStart,
    BankSession,
    BankUnavailableError,
    ConsentExpiredError,
    EnableBankingClient,
    NetworkError,
    RateLimitedError,
    SessionStatus,
)
from finsync.providers.enable_banking.mapper import MappingError
from tests.fakes import FixedClock

APP_ID = "a1b2c3d4-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
NOW_EPOCH = 1796119200
UID = "0f0e0d0c-0000-4000-8000-000000000001"
ZABKA = {
    "entry_reference": "REF-1",
    "transaction_amount": {"currency": "PLN", "amount": "5.99"},
    "credit_debit_indicator": "DBIT",
    "status": "BOOK",
    "booking_date": "2026-11-03",
    "remittance_information": ["ZABKA Z1234"],
    "creditor": {"name": "Zabka Polska"},
}
SALARY = {
    "transaction_amount": {"currency": "PLN", "amount": "8500.00"},
    "credit_debit_indicator": "CRDT",
    "status": "BOOK",
    "booking_date": "2026-11-10",
    "remittance_information": ["Wynagrodzenie"],
    "debtor": {"name": "ACME Sp. z o.o."},
}


@dataclass
class FakeEnableBanking:
    responses: list[httpx.Response]
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


def ok(body: object) -> httpx.Response:
    return httpx.Response(200, json=body)


def error(status_code: int, code: str | None, message: str) -> httpx.Response:
    body: dict[str, object] = {"message": message, "code": status_code}
    if code is not None:
        body["error"] = code
    return httpx.Response(status_code, json=body)


@pytest.fixture(scope="module")
def private_key() -> RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def private_key_pem(private_key: RSAPrivateKey) -> bytes:
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


@dataclass
class Harness:
    server: FakeEnableBanking
    client: EnableBankingClient
    calls: list[tuple[str, int | None]]


class HarnessFactory(Protocol):
    def __call__(self, *responses: httpx.Response) -> Harness: ...


@pytest.fixture
def make_harness(private_key_pem: bytes) -> HarnessFactory:
    def build(*responses: httpx.Response) -> Harness:
        server = FakeEnableBanking(list(responses))
        calls: list[tuple[str, int | None]] = []
        client = EnableBankingClient(
            http=httpx.Client(transport=httpx.MockTransport(server)),
            app_id=APP_ID,
            private_key_pem=private_key_pem,
            clock=FixedClock(NOW),
            call_log=lambda endpoint, status: calls.append((endpoint, status)),
        )
        return Harness(server=server, client=client, calls=calls)

    return build


def query(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


def described(request: httpx.Request) -> tuple[str, str, str, dict[str, str], object]:
    body = json.loads(request.content) if request.content else None
    return (request.method, request.url.host, request.url.path, query(request), body)


def bearer(request: httpx.Request, private_key: RSAPrivateKey) -> tuple[str, str, object]:
    scheme, token = request.headers["Authorization"].split(" ")
    claims = jwt.decode(
        token,
        private_key.public_key(),
        algorithms=["RS256"],
        audience="api.enablebanking.com",
        options={"verify_exp": False, "verify_iat": False},
    )
    return (scheme, jwt.get_unverified_header(token)["kid"], claims["iat"])


def test_requests_go_to_api_host_with_signed_bearer_token(
    make_harness: HarnessFactory, private_key: RSAPrivateKey
) -> None:
    harness = make_harness(ok({"aspsps": []}))

    harness.client.list_aspsps("PL")

    assert [
        (r.url.scheme, r.url.host, *bearer(r, private_key)) for r in harness.server.requests
    ] == [("https", "api.enablebanking.com", "Bearer", APP_ID, NOW_EPOCH)]


def test_aspsps_are_listed_for_country(make_harness: HarnessFactory) -> None:
    harness = make_harness(
        ok(
            {
                "aspsps": [
                    {
                        "name": "Bank Millennium",
                        "country": "PL",
                        "maximum_consent_validity": 15552000,
                        "psu_types": ["personal"],
                    }
                ]
            }
        )
    )

    result = harness.client.list_aspsps("PL")

    assert (result, [described(r) for r in harness.server.requests]) == (
        [Aspsp(name="Bank Millennium", country="PL", maximum_consent_validity=15552000)],
        [("GET", "api.enablebanking.com", "/aspsps", {"country": "PL"}, None)],
    )


def test_authorization_is_started_with_consent_end_and_state(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(
        ok({"url": "https://bank.example/auth", "authorization_id": "auth-1", "psu_id_hash": "h"})
    )

    result = harness.client.start_authorization(
        aspsp_name="Bank Millennium",
        country="PL",
        valid_until=datetime(2027, 5, 30, 10, 0, tzinfo=UTC),
        redirect_url="http://localhost:8765/callback",
        state="state-123",
    )

    assert (result, [described(r) for r in harness.server.requests]) == (
        AuthorizationStart(url="https://bank.example/auth", authorization_id="auth-1"),
        [
            (
                "POST",
                "api.enablebanking.com",
                "/auth",
                {},
                {
                    "access": {"valid_until": "2027-05-30T10:00:00+00:00"},
                    "aspsp": {"name": "Bank Millennium", "country": "PL"},
                    "state": "state-123",
                    "redirect_url": "http://localhost:8765/callback",
                    "psu_type": "personal",
                },
            )
        ],
    )


def test_session_is_created_from_authorization_code(make_harness: HarnessFactory) -> None:
    harness = make_harness(
        ok(
            {
                "session_id": "sess-1",
                "access": {"valid_until": "2027-05-30T10:00:00.000000+00:00"},
                "accounts": [
                    {
                        "uid": UID,
                        "account_id": {"iban": "PL00123456789012345678901234"},
                        "currency": "PLN",
                        "details": "Konto 360",
                    }
                ],
            }
        )
    )

    result = harness.client.create_session("code-1")

    assert (result, [described(r) for r in harness.server.requests]) == (
        BankSession(
            session_id="sess-1",
            valid_until=datetime(2027, 5, 30, 10, 0, tzinfo=UTC),
            accounts=(
                BankAccount(
                    external_uid=UID,
                    iban="PL00123456789012345678901234",
                    name="Konto 360",
                    currency="PLN",
                ),
            ),
        ),
        [("POST", "api.enablebanking.com", "/sessions", {}, {"code": "code-1"})],
    )


def test_session_status_and_consent_end_are_read(make_harness: HarnessFactory) -> None:
    harness = make_harness(
        ok(
            {
                "status": "AUTHORIZED",
                "access": {"valid_until": "2027-05-30T10:00:00+00:00"},
                "accounts": [UID],
            }
        )
    )

    result = harness.client.get_session("sess-1")

    assert (result, [described(r) for r in harness.server.requests]) == (
        SessionStatus(status="AUTHORIZED", valid_until=datetime(2027, 5, 30, 10, 0, tzinfo=UTC)),
        [("GET", "api.enablebanking.com", "/sessions/sess-1", {}, None)],
    )


def test_transactions_are_fetched_across_all_pages(make_harness: HarnessFactory) -> None:
    harness = make_harness(
        ok({"transactions": [ZABKA], "continuation_key": "page-2"}),
        ok({"transactions": [], "continuation_key": "page-3"}),
        ok({"transactions": [SALARY], "continuation_key": None}),
    )

    result = harness.client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))

    assert result == [
        BankTransaction(
            external_id="REF-1",
            booking_date=date(2026, 11, 3),
            value_date=None,
            amount_minor=-599,
            currency="PLN",
            description="ZABKA Z1234",
            counterparty="Zabka Polska",
        ),
        BankTransaction(
            external_id=None,
            booking_date=date(2026, 11, 10),
            value_date=None,
            amount_minor=850000,
            currency="PLN",
            description="Wynagrodzenie",
            counterparty="ACME Sp. z o.o.",
        ),
    ]


def test_each_page_request_repeats_filters_and_adds_continuation_key(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(
        ok({"transactions": [], "continuation_key": "page-2"}),
        ok({"transactions": [], "continuation_key": None}),
    )

    harness.client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))

    filters = {"date_from": "2026-11-01", "date_to": "2026-11-30"}
    assert [(r.url.path, query(r)) for r in harness.server.requests] == [
        (f"/accounts/{UID}/transactions", filters),
        (f"/accounts/{UID}/transactions", {**filters, "continuation_key": "page-2"}),
    ]


def test_missing_continuation_key_ends_pagination(make_harness: HarnessFactory) -> None:
    harness = make_harness(ok({"transactions": [ZABKA]}))

    result = harness.client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))

    assert ([r.url.path for r in harness.server.requests], [t.external_id for t in result]) == (
        [f"/accounts/{UID}/transactions"],
        ["REF-1"],
    )


def test_balance_is_read_from_balances_endpoint(make_harness: HarnessFactory) -> None:
    harness = make_harness(
        ok(
            {
                "balances": [
                    {
                        "name": "Saldo",
                        "balance_amount": {"currency": "PLN", "amount": "1234.56"},
                        "balance_type": "CLBD",
                        "reference_date": "2026-11-30",
                    }
                ]
            }
        )
    )

    result = harness.client.fetch_balance(UID, date(2026, 12, 1))

    assert (result, [described(r) for r in harness.server.requests]) == (
        BankBalance(amount_minor=123456, currency="PLN", as_of=date(2026, 11, 30)),
        [("GET", "api.enablebanking.com", f"/accounts/{UID}/balances", {}, None)],
    )


def test_every_call_is_logged_with_endpoint_and_status(make_harness: HarnessFactory) -> None:
    harness = make_harness(
        ok({"transactions": [], "continuation_key": "page-2"}),
        ok({"transactions": [], "continuation_key": None}),
        ok(
            {
                "balances": [
                    {"balance_type": "CLBD", "balance_amount": {"currency": "PLN", "amount": "1"}}
                ]
            }
        ),
    )

    harness.client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))
    harness.client.fetch_balance(UID, date(2026, 12, 1))

    assert harness.calls == [
        (f"GET /accounts/{UID}/transactions", 200),
        (f"GET /accounts/{UID}/transactions", 200),
        (f"GET /accounts/{UID}/balances", 200),
    ]


@pytest.mark.parametrize(
    ("response", "expected_type", "message"),
    [
        (
            error(401, "EXPIRED_SESSION", "Session expired"),
            ConsentExpiredError,
            r"^Bank consent has expired\. Run 'finsync connect' to renew it\.$",
        ),
        (
            error(429, "ASPSP_RATE_LIMIT_EXCEEDED", "Too many requests"),
            RateLimitedError,
            r"^Bank rate limit exceeded\. Try again later\.$",
        ),
        (
            error(429, None, "Too many requests"),
            RateLimitedError,
            r"^Bank rate limit exceeded\. Try again later\.$",
        ),
        (
            error(500, "ASPSP_ERROR", "Bank timeout"),
            BankUnavailableError,
            r"^Bank is temporarily unavailable: Bank timeout$",
        ),
        (
            error(500, None, "Internal error"),
            BankUnavailableError,
            r"^Bank is temporarily unavailable: Internal error$",
        ),
        (
            error(503, None, "Service unavailable"),
            BankUnavailableError,
            r"^Bank is temporarily unavailable: Service unavailable$",
        ),
        (
            error(401, "UNAUTHORIZED_ACCESS", "Invalid JWT"),
            ApiError,
            r"^Enable Banking request failed \(HTTP 401\): Invalid JWT$",
        ),
        (
            error(400, "WRONG_TRANSACTIONS_PERIOD", "Wrong period"),
            ApiError,
            r"^Enable Banking request failed \(HTTP 400\): Wrong period$",
        ),
        (
            httpx.Response(502, text="<html>Bad gateway</html>"),
            BankUnavailableError,
            r"^Bank is temporarily unavailable: HTTP 502$",
        ),
        (
            httpx.Response(400, json=[]),
            ApiError,
            r"^Enable Banking request failed \(HTTP 400\): HTTP 400$",
        ),
        (
            httpx.Response(400, json={"message": 123}),
            ApiError,
            r"^Enable Banking request failed \(HTTP 400\): HTTP 400$",
        ),
        (
            httpx.Response(404, text="not json"),
            ApiError,
            r"^Enable Banking request failed \(HTTP 404\): HTTP 404$",
        ),
    ],
    ids=[
        "expired-session",
        "rate-limit-code",
        "rate-limit-status",
        "aspsp-error",
        "server-error-500",
        "server-error",
        "other-401",
        "client-error",
        "non-json-server-error",
        "list-body",
        "non-text-message",
        "non-json-client-error",
    ],
)
def test_error_responses_become_readable_provider_errors(
    make_harness: HarnessFactory,
    response: httpx.Response,
    expected_type: type[ProviderError],
    message: str,
) -> None:
    harness = make_harness(response)

    with pytest.raises(expected_type, match=message):
        harness.client.fetch_balance(UID, date(2026, 12, 1))
    assert harness.calls == [(f"GET /accounts/{UID}/balances", response.status_code)]


def test_network_failure_is_reported_and_logged_without_status(
    private_key_pem: bytes,
) -> None:
    calls: list[tuple[str, int | None]] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = EnableBankingClient(
        http=httpx.Client(transport=httpx.MockTransport(refuse)),
        app_id=APP_ID,
        private_key_pem=private_key_pem,
        clock=FixedClock(NOW),
        call_log=lambda endpoint, status: calls.append((endpoint, status)),
    )

    with pytest.raises(NetworkError, match=r"^Cannot reach Enable Banking: connection refused$"):
        client.fetch_balance(UID, date(2026, 12, 1))
    assert calls == [(f"GET /accounts/{UID}/balances", None)]


def test_empty_continuation_key_ends_pagination(make_harness: HarnessFactory) -> None:
    harness = make_harness(ok({"transactions": [ZABKA], "continuation_key": ""}))

    result = harness.client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))

    assert ([r.url.path for r in harness.server.requests], [t.external_id for t in result]) == (
        [f"/accounts/{UID}/transactions"],
        ["REF-1"],
    )


def test_balance_without_reference_date_is_dated_with_given_day(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(
        ok(
            {
                "balances": [
                    {"balance_type": "CLBD", "balance_amount": {"currency": "PLN", "amount": "1"}}
                ]
            }
        )
    )

    result = harness.client.fetch_balance(UID, date(2026, 12, 1))

    assert result == BankBalance(amount_minor=100, currency="PLN", as_of=date(2026, 12, 1))


SESSION = {"session_id": "sess-1", "access": {"valid_until": "2027-05-30T10:00:00+00:00"}}


@pytest.mark.parametrize(
    ("response", "operation", "expected"),
    [
        (ok({"aspsps": []}), lambda c: c.list_aspsps("PL"), ("GET /aspsps", 200)),
        (
            ok({"url": "https://bank.example/auth", "authorization_id": "auth-1"}),
            lambda c: c.start_authorization(
                "Bank Millennium", "PL", datetime(2027, 5, 30, tzinfo=UTC), "http://cb", "s"
            ),
            ("POST /auth", 200),
        ),
        (
            ok({**SESSION, "accounts": []}),
            lambda c: c.create_session("code-1"),
            ("POST /sessions", 200),
        ),
        (
            ok({**SESSION, "status": "AUTHORIZED"}),
            lambda c: c.get_session("sess-1"),
            ("GET /sessions/sess-1", 200),
        ),
    ],
    ids=["aspsps", "auth", "create-session", "get-session"],
)
def test_session_and_authorization_calls_are_logged_with_upper_case_methods(
    make_harness: HarnessFactory,
    response: httpx.Response,
    operation: Callable[[EnableBankingClient], object],
    expected: tuple[str, int],
) -> None:
    harness = make_harness(response)

    operation(harness.client)

    assert harness.calls == [expected]


PENDING = {
    "transaction_amount": {"currency": "PLN", "amount": "103.81"},
    "credit_debit_indicator": "DBIT",
    "status": "PDNG",
    "transaction_date": "2026-11-30",
    "remittance_information": ["ORLEN"],
}


def reporting_client(
    private_key_pem: bytes, *responses: httpx.Response
) -> tuple[EnableBankingClient, list[str]]:
    server = FakeEnableBanking(list(responses))
    reports: list[str] = []
    client = EnableBankingClient(
        http=httpx.Client(transport=httpx.MockTransport(server)),
        app_id=APP_ID,
        private_key_pem=private_key_pem,
        clock=FixedClock(NOW),
        report=reports.append,
    )
    return client, reports


def test_transactions_are_reported_by_status_and_only_booked_are_returned(
    private_key_pem: bytes,
) -> None:
    client, reports = reporting_client(
        private_key_pem,
        ok({"transactions": [PENDING, ZABKA], "continuation_key": "page-2"}),
        ok({"transactions": [SALARY, {**PENDING, "status": None}], "continuation_key": None}),
    )

    result = client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))

    assert ([t.description for t in result], reports) == (
        ["ZABKA Z1234", "Wynagrodzenie"],
        ["Bank transactions by status: BOOK 2, PDNG 1, none 1."],
    )


def test_balance_types_are_reported_with_the_one_used(private_key_pem: bytes) -> None:
    client, reports = reporting_client(
        private_key_pem,
        ok(
            {
                "balances": [
                    {
                        "balance_amount": {"currency": "PLN", "amount": "11.79"},
                        "balance_type": "ITAV",
                    },
                    {
                        "balance_amount": {"currency": "PLN", "amount": "115.60"},
                        "balance_type": "CLBD",
                    },
                ]
            }
        ),
    )

    client.fetch_balance(UID, date(2026, 12, 1))

    assert reports == ["Bank balance types: CLBD, ITAV; using CLBD."]


def test_empty_transaction_list_is_reported(private_key_pem: bytes) -> None:
    client, reports = reporting_client(private_key_pem, ok({"transactions": []}))

    client.fetch_transactions(UID, date(2026, 11, 1), date(2026, 11, 30))

    assert reports == ["Bank transactions by status: none."]


@pytest.mark.parametrize(
    ("balances", "expected"),
    [
        ([], "Bank balance types: none; using none."),
        (
            [{"balance_type": "OTHR"}, {"balance_type": None}],
            "Bank balance types: OTHR, none; using none.",
        ),
    ],
)
def test_balance_types_are_reported_even_without_a_supported_type(
    private_key_pem: bytes, balances: list[dict[str, object]], expected: str
) -> None:
    client, reports = reporting_client(private_key_pem, ok({"balances": balances}))

    with pytest.raises(MappingError):
        client.fetch_balance(UID, date(2026, 12, 1))

    assert reports == [expected]
