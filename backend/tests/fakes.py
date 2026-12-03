from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from finsync.categorize.llm import LlmError
from finsync.providers.base import (
    BankAccount,
    BankBalance,
    BankTransaction,
    ProviderError,
    UnknownAccountError,
)
from finsync.secrets import SecretName


class InMemorySecretStore:
    def __init__(self, initial: dict[SecretName, str] | None = None) -> None:
        self.values: dict[SecretName, str] = dict(initial or {})

    def get(self, name: SecretName) -> str | None:
        return self.values.get(name)

    def set(self, name: SecretName, value: str) -> None:
        self.values[name] = value

    def delete(self, name: SecretName) -> bool:
        return self.values.pop(name, None) is not None


def fixed_token(nbytes: int) -> str:
    return "f" * (nbytes * 2)


class FixedClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def now(self) -> datetime:
        return self.moment


@dataclass
class FakeBankProvider:
    accounts: list[BankAccount]
    transactions: dict[str, list[BankTransaction]] = field(default_factory=dict)
    balances: dict[str, BankBalance] = field(default_factory=dict)
    failing_accounts: set[str] = field(default_factory=set)
    failing_balances: set[str] = field(default_factory=set)
    fail_listing: bool = False
    requests: list[tuple[str, date, date]] = field(default_factory=list)
    balance_requests: list[str] = field(default_factory=list)
    call_log: Callable[[str, int | None], None] | None = None

    @property
    def name(self) -> str:
        return "fake"

    def list_accounts(self) -> list[BankAccount]:
        if self.fail_listing:
            raise ProviderError("Bank is unavailable.")
        return list(self.accounts)

    def fetch_transactions(
        self, account: BankAccount, date_from: date, date_to: date
    ) -> list[BankTransaction]:
        self.requests.append((account.external_uid, date_from, date_to))
        if self.call_log is not None:
            status = 401 if account.iban in self.failing_accounts else 200
            self.call_log(f"GET /accounts/{account.external_uid}/transactions", status)
        if account.iban in self.failing_accounts:
            raise ProviderError("Consent expired.")
        if account.external_uid not in self.transactions:
            raise UnknownAccountError(account.external_uid)
        return [
            t
            for t in self.transactions[account.external_uid]
            if date_from <= t.booking_date <= date_to
        ]

    def fetch_balance(self, account: BankAccount) -> BankBalance:
        self.balance_requests.append(account.external_uid)
        if self.call_log is not None:
            self.call_log(f"GET /accounts/{account.external_uid}/balances", 200)
        if account.iban in self.failing_balances:
            raise ProviderError("Balance unavailable.")
        return self.balances[account.external_uid]


class FakeLlmClient:
    def __init__(self, responses: Sequence[str] = (), error: LlmError | None = None) -> None:
        self.responses = list(responses)
        self.error = error
        self.requests: list[tuple[str, str]] = []

    def complete(self, system: str, prompt: str) -> str:
        self.requests.append((system, prompt))
        if self.error is not None:
            raise self.error
        return self.responses.pop(0)
