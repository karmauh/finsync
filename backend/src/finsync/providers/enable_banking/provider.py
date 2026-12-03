from collections.abc import Sequence
from datetime import date
from typing import Protocol

from finsync.providers.base import BankAccount, BankBalance, BankTransaction

PROVIDER_NAME = "enable_banking"


class AccountDataClient(Protocol):
    def fetch_transactions(
        self, account_uid: str, date_from: date, date_to: date
    ) -> list[BankTransaction]: ...

    def fetch_balance(self, account_uid: str, today: date) -> BankBalance: ...


class EnableBankingProvider:
    def __init__(
        self, client: AccountDataClient, accounts: Sequence[BankAccount], today: date
    ) -> None:
        self._client = client
        self._accounts = tuple(accounts)
        self._today = today

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def list_accounts(self) -> list[BankAccount]:
        return list(self._accounts)

    def fetch_transactions(
        self, account: BankAccount, date_from: date, date_to: date
    ) -> list[BankTransaction]:
        return self._client.fetch_transactions(account.external_uid, date_from, date_to)

    def fetch_balance(self, account: BankAccount) -> BankBalance:
        return self._client.fetch_balance(account.external_uid, self._today)
