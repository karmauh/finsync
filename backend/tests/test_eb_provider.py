from datetime import UTC, date, datetime

import httpx

from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from finsync.providers.enable_banking.client import EnableBankingClient
from finsync.providers.enable_banking.provider import EnableBankingProvider
from tests.fakes import FixedClock

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
TODAY = date(2026, 12, 1)
MAIN = BankAccount(
    external_uid="uid-1", iban="PL00123456789012345678901234", name="Konto 360", currency="PLN"
)
EURO = BankAccount(
    external_uid="uid-2", iban="PL00123456789012345678905678", name="Konto EUR", currency="EUR"
)


def make_provider(
    pem: bytes, responses: list[httpx.Response], seen: list[httpx.Request]
) -> EnableBankingProvider:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses.pop(0)

    client = EnableBankingClient(
        http=httpx.Client(transport=httpx.MockTransport(handle)),
        app_id="app-1",
        private_key_pem=pem,
        clock=FixedClock(NOW),
    )
    return EnableBankingProvider(client, [MAIN, EURO], TODAY)


def test_provider_is_named_enable_banking(eb_private_key_pem: bytes) -> None:
    provider = make_provider(eb_private_key_pem, [], [])

    result = provider.name

    assert result == "enable_banking"


def test_provider_lists_accounts_of_stored_session_in_order(eb_private_key_pem: bytes) -> None:
    seen: list[httpx.Request] = []
    provider = make_provider(eb_private_key_pem, [], seen)

    result = provider.list_accounts()

    assert (result, seen) == ([MAIN, EURO], [])


def test_transactions_are_fetched_for_session_uid_of_the_account(
    eb_private_key_pem: bytes,
) -> None:
    seen: list[httpx.Request] = []
    page = {
        "transactions": [
            {
                "entry_reference": "REF-1",
                "transaction_amount": {"currency": "EUR", "amount": "20.00"},
                "credit_debit_indicator": "DBIT",
                "status": "BOOK",
                "booking_date": "2026-11-20",
                "remittance_information": ["BOOKING.COM"],
            }
        ]
    }
    provider = make_provider(eb_private_key_pem, [httpx.Response(200, json=page)], seen)

    result = provider.fetch_transactions(EURO, date(2026, 11, 1), date(2026, 12, 1))

    assert (result, [(r.url.path, dict(r.url.params)) for r in seen]) == (
        [
            BankTransaction(
                external_id="REF-1",
                booking_date=date(2026, 11, 20),
                value_date=None,
                amount_minor=-2000,
                currency="EUR",
                description="BOOKING.COM",
                counterparty=None,
            )
        ],
        [
            (
                "/accounts/uid-2/transactions",
                {
                    "date_from": "2026-11-01",
                    "date_to": "2026-12-01",
                    "transaction_status": "BOOK",
                },
            )
        ],
    )


def test_balance_is_fetched_for_session_uid_and_dated_with_provider_day(
    eb_private_key_pem: bytes,
) -> None:
    seen: list[httpx.Request] = []
    body = {
        "balances": [
            {"balance_type": "CLBD", "balance_amount": {"currency": "PLN", "amount": "10.50"}}
        ]
    }
    provider = make_provider(eb_private_key_pem, [httpx.Response(200, json=body)], seen)

    result = provider.fetch_balance(MAIN)

    assert (result, [r.url.path for r in seen]) == (
        BankBalance(amount_minor=1050, currency="PLN", as_of=TODAY),
        ["/accounts/uid-1/balances"],
    )
