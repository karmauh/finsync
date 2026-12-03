import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import Engine
from sqlmodel import Session, col, select

from finsync.db.models import Account, Consent
from finsync.providers.base import BankAccount
from finsync.providers.enable_banking.client import EnableBankingClient
from finsync.providers.enable_banking.connect import (
    AspspNotFoundError,
    AuthorizationError,
    BankDeniedError,
    ConnectResult,
    MissingCodeError,
    StateMismatchError,
    connect_bank,
)
from finsync.secrets import SecretName, Secrets, StoredBankSession
from tests.fakes import FixedClock, InMemorySecretStore

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
CONSENT_END = datetime(2027, 5, 30, 10, 0, tzinfo=UTC)
REDIRECT_URL = "http://localhost:8765/callback"
AUTH_URL = "https://bank.example/auth?id=auth-1"
MAIN_HASH = "2ef8fe4445e8a5180e36b0ee4433f3eb931dc34aed68055f340752245bfdb766"
EURO_HASH = "50202f60d90cd8247903418a0c6410db46be9250d9bf1357fc3b1cc0804458c8"
MAIN = BankAccount(
    external_uid="uid-1", iban="PL00123456789012345678901234", name="Konto 360", currency="PLN"
)
EURO = BankAccount(
    external_uid="uid-2", iban="PL00123456789012345678905678", name="Konto EUR", currency="EUR"
)
MILLENNIUM = {"name": "Bank Millennium", "country": "PL", "maximum_consent_validity": 15552000}
MAIN_ACCOUNT = {
    "uid": "uid-1",
    "account_id": {"iban": "PL00123456789012345678901234"},
    "currency": "PLN",
    "details": "Konto 360",
}
SESSION = {
    "session_id": "sess-1",
    "access": {"valid_until": "2027-05-30T10:00:00+00:00"},
    "accounts": [
        MAIN_ACCOUNT,
        {
            "uid": "uid-2",
            "account_id": {"iban": "PL00123456789012345678905678"},
            "currency": "EUR",
            "details": "Konto EUR",
        },
    ],
}


@dataclass
class Bank:
    responses: list[httpx.Response]
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


@dataclass
class Browser:
    redirect: str
    opened: list[str] = field(default_factory=list)

    def __call__(self, url: str) -> str:
        self.opened.append(url)
        return self.redirect


@dataclass
class Setup:
    bank: Bank
    browser: Browser
    store: InMemorySecretStore
    client: EnableBankingClient


def standard_responses() -> list[httpx.Response]:
    return [
        httpx.Response(200, json={"aspsps": [MILLENNIUM]}),
        httpx.Response(200, json={"url": AUTH_URL, "authorization_id": "auth-1"}),
        httpx.Response(200, json=SESSION),
    ]


def make_setup(
    pem: bytes,
    responses: list[httpx.Response],
    redirect: str = f"{REDIRECT_URL}?code=code-1&state=state-1",
) -> Setup:
    bank = Bank(responses)
    client = EnableBankingClient(
        http=httpx.Client(transport=httpx.MockTransport(bank)),
        app_id="app-1",
        private_key_pem=pem,
        clock=FixedClock(NOW),
    )
    return Setup(
        bank=bank,
        browser=Browser(redirect),
        store=InMemorySecretStore({SecretName.IBAN_HASH_SALT: "test-salt"}),
        client=client,
    )


def run_connect(setup: Setup, engine: Engine) -> ConnectResult:
    return connect_bank(
        client=setup.client,
        engine=engine,
        secrets=Secrets(setup.store),
        clock=FixedClock(NOW),
        receive_redirect=setup.browser,
        state_factory=lambda: "state-1",
        redirect_url=REDIRECT_URL,
    )


def described(request: httpx.Request) -> tuple[str, str, dict[str, str], object]:
    body = json.loads(request.content) if request.content else None
    return (request.method, request.url.path, dict(request.url.params), body)


def consents(engine: Engine) -> list[tuple[str, str, str, datetime, str, datetime]]:
    with Session(engine) as session:
        rows = session.exec(select(Consent).order_by(col(Consent.id))).all()
    return [
        (r.provider, r.session_id, r.aspsp_name, r.valid_until, r.status, r.created_at)
        for r in rows
    ]


def accounts(engine: Engine) -> list[tuple[str, str, str, str | None, str, str, str]]:
    with Session(engine) as session:
        sessions = {c.id: c.session_id for c in session.exec(select(Consent)).all()}
        rows = session.exec(select(Account).order_by(col(Account.id))).all()
    return [
        (
            r.provider,
            r.iban_hash,
            r.external_uid,
            sessions.get(r.consent_id),
            r.name,
            r.iban_masked,
            r.currency,
        )
        for r in rows
    ]


def test_connect_returns_consent_end_and_session_accounts(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses())

    result = run_connect(setup, engine)

    assert result == ConnectResult(valid_until=CONSENT_END, accounts=(MAIN, EURO))


def test_connect_requests_longest_consent_the_bank_allows(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses())

    run_connect(setup, engine)

    assert [described(r) for r in setup.bank.requests] == [
        ("GET", "/aspsps", {"country": "PL"}, None),
        (
            "POST",
            "/auth",
            {},
            {
                "access": {"valid_until": "2027-05-30T10:00:00+00:00"},
                "aspsp": {"name": "Bank Millennium", "country": "PL"},
                "state": "state-1",
                "redirect_url": REDIRECT_URL,
                "psu_type": "personal",
            },
        ),
        ("POST", "/sessions", {}, {"code": "code-1"}),
    ]


def test_connect_sends_user_to_bank_authorization_page(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses())

    run_connect(setup, engine)

    assert setup.browser.opened == [AUTH_URL]


def test_connect_stores_session_with_ibans_in_keychain(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses())

    run_connect(setup, engine)

    assert Secrets(setup.store).load_bank_session() == StoredBankSession(
        session_id="sess-1", accounts=(MAIN, EURO)
    )


def test_connect_records_active_consent(eb_private_key_pem: bytes, engine: Engine) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses())

    run_connect(setup, engine)

    assert consents(engine) == [
        ("enable_banking", "sess-1", "Bank Millennium", CONSENT_END, "active", NOW)
    ]


def test_connect_stores_accounts_by_hashed_iban_linked_to_consent(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses())

    run_connect(setup, engine)

    assert accounts(engine) == [
        ("enable_banking", MAIN_HASH, "uid-1", "sess-1", "Konto 360", "****1234", "PLN"),
        ("enable_banking", EURO_HASH, "uid-2", "sess-1", "Konto EUR", "****5678", "EUR"),
    ]


def test_reconnect_reuses_existing_accounts_and_revokes_previous_consent(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    run_connect(make_setup(eb_private_key_pem, standard_responses()), engine)
    renewed = {
        **SESSION,
        "session_id": "sess-2",
        "accounts": [{**MAIN_ACCOUNT, "uid": "uid-9"}],
    }
    responses = standard_responses()
    responses[2] = httpx.Response(200, json=renewed)
    setup = make_setup(eb_private_key_pem, responses)

    run_connect(setup, engine)

    assert (consents(engine), accounts(engine)) == (
        [
            ("enable_banking", "sess-1", "Bank Millennium", CONSENT_END, "revoked", NOW),
            ("enable_banking", "sess-2", "Bank Millennium", CONSENT_END, "active", NOW),
        ],
        [
            ("enable_banking", MAIN_HASH, "uid-9", "sess-2", "Konto 360", "****1234", "PLN"),
            ("enable_banking", EURO_HASH, "uid-2", "sess-1", "Konto EUR", "****5678", "EUR"),
        ],
    )


def test_unknown_bank_is_rejected_before_authorization(
    eb_private_key_pem: bytes, engine: Engine
) -> None:
    other = {"name": "Other Bank", "country": "PL", "maximum_consent_validity": 100}
    setup = make_setup(eb_private_key_pem, [httpx.Response(200, json={"aspsps": [other]})])

    with pytest.raises(
        AspspNotFoundError,
        match=r"^Bank 'Bank Millennium' \(PL\) is not available in Enable Banking\.$",
    ):
        run_connect(setup, engine)
    assert (setup.browser.opened, setup.store.values, consents(engine)) == (
        [],
        {SecretName.IBAN_HASH_SALT: "test-salt"},
        [],
    )


@pytest.mark.parametrize(
    ("redirect", "expected_type", "message"),
    [
        (
            f"{REDIRECT_URL}?code=code-1&state=forged",
            StateMismatchError,
            r"^Authorization response state does not match the request\.$",
        ),
        (
            f"{REDIRECT_URL}?code=code-1",
            StateMismatchError,
            r"^Authorization response state does not match the request\.$",
        ),
        (
            f"{REDIRECT_URL}?state=state-1&error=access_denied&error_description=User+cancelled",
            BankDeniedError,
            r"^Bank authorization failed: access_denied: User cancelled$",
        ),
        (
            f"{REDIRECT_URL}?state=state-1&error=access_denied",
            BankDeniedError,
            r"^Bank authorization failed: access_denied: no description$",
        ),
        (
            f"{REDIRECT_URL}?state=state-1",
            MissingCodeError,
            r"^Authorization response has no code\.$",
        ),
        (
            f"{REDIRECT_URL}?state=state-1&code=",
            MissingCodeError,
            r"^Authorization response has no code\.$",
        ),
    ],
    ids=[
        "forged-state",
        "missing-state",
        "bank-error",
        "bank-error-without-description",
        "missing-code",
        "empty-code",
    ],
)
def test_invalid_redirect_stops_connect_without_creating_session(
    eb_private_key_pem: bytes,
    engine: Engine,
    redirect: str,
    expected_type: type[AuthorizationError],
    message: str,
) -> None:
    setup = make_setup(eb_private_key_pem, standard_responses(), redirect=redirect)

    with pytest.raises(expected_type, match=message):
        run_connect(setup, engine)
    assert (
        [r.url.path for r in setup.bank.requests],
        setup.store.values,
        consents(engine),
        accounts(engine),
    ) == (["/aspsps", "/auth"], {SecretName.IBAN_HASH_SALT: "test-salt"}, [], [])
