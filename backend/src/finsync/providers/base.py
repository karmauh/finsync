from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol


class ProviderError(Exception):
    pass


class UnknownAccountError(ProviderError):
    def __init__(self, external_uid: str) -> None:
        super().__init__(f"Unknown account: {external_uid}")


class ProviderUnavailableError(ProviderError):
    pass


@dataclass(frozen=True)
class BankAccount:
    external_uid: str
    iban: str
    name: str
    currency: str


@dataclass(frozen=True)
class BankTransaction:
    external_id: str | None
    booking_date: date
    value_date: date | None
    amount_minor: int
    currency: str
    description: str
    counterparty: str | None
    raw: Mapping[str, object] = field(default_factory=dict, compare=False)
    counterparty_account: str | None = None


@dataclass(frozen=True)
class BankBalance:
    amount_minor: int
    currency: str
    as_of: date


class BankProvider(Protocol):
    @property
    def name(self) -> str: ...

    def list_accounts(self) -> list[BankAccount]: ...

    def fetch_transactions(
        self, account: BankAccount, date_from: date, date_to: date
    ) -> list[BankTransaction]: ...

    def fetch_balance(self, account: BankAccount) -> BankBalance: ...
