import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError

from finsync.providers.base import BankAccount

SERVICE_NAME = "finsync"
IBAN_SALT_BYTES = 32


class SecretName(StrEnum):
    ANTHROPIC_API_KEY = "anthropic_api_key"
    IBAN_HASH_SALT = "iban_hash_salt"
    EB_SESSION = "eb_session"


class EmptySecretError(ValueError):
    def __init__(self, name: SecretName) -> None:
        super().__init__(f"Secret {name.value} must not be empty.")


class InvalidBankSessionError(ValueError):
    def __init__(self) -> None:
        super().__init__("Stored bank session is invalid. Run 'finsync connect' again.")


@dataclass(frozen=True)
class StoredBankSession:
    session_id: str
    accounts: tuple[BankAccount, ...]


class SecretStore(Protocol):
    def get(self, name: SecretName) -> str | None: ...

    def set(self, name: SecretName, value: str) -> None: ...

    def delete(self, name: SecretName) -> bool: ...


class KeyringSecretStore:
    def __init__(self, service: str = SERVICE_NAME) -> None:
        self._service = service

    def get(self, name: SecretName) -> str | None:
        return keyring.get_password(self._service, name.value)

    def set(self, name: SecretName, value: str) -> None:
        keyring.set_password(self._service, name.value, value)

    def delete(self, name: SecretName) -> bool:
        try:
            keyring.delete_password(self._service, name.value)
        except PasswordDeleteError:
            return False
        return True


class Secrets:
    def __init__(
        self,
        store: SecretStore,
        token_factory: Callable[[int], str] = secrets.token_hex,
    ) -> None:
        self._store = store
        self._token_factory = token_factory

    def get(self, name: SecretName) -> str | None:
        return self._store.get(name)

    def set(self, name: SecretName, value: str) -> None:
        if not value.strip():
            raise EmptySecretError(name)
        self._store.set(name, value)

    def delete(self, name: SecretName) -> bool:
        return self._store.delete(name)

    def anthropic_api_key(self) -> str | None:
        return self._store.get(SecretName.ANTHROPIC_API_KEY)

    def get_or_create_iban_salt(self) -> str:
        salt = self._store.get(SecretName.IBAN_HASH_SALT)
        if salt is None:
            salt = self._token_factory(IBAN_SALT_BYTES)
            self._store.set(SecretName.IBAN_HASH_SALT, salt)
        return salt

    def save_bank_session(self, session_id: str, accounts: Sequence[BankAccount]) -> None:
        payload = {
            "session_id": session_id,
            "accounts": [
                {
                    "uid": account.external_uid,
                    "iban": account.iban,
                    "name": account.name,
                    "currency": account.currency,
                }
                for account in accounts
            ],
        }
        self.set(
            SecretName.EB_SESSION,
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
        )

    def load_bank_session(self) -> StoredBankSession | None:
        raw = self._store.get(SecretName.EB_SESSION)
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as error:
            raise InvalidBankSessionError from error
        if not isinstance(data, dict):
            raise InvalidBankSessionError
        session_id = data.get("session_id")
        items = data.get("accounts")
        if not isinstance(session_id, str) or not isinstance(items, list):
            raise InvalidBankSessionError
        return StoredBankSession(
            session_id=session_id, accounts=tuple(_stored_account(item) for item in items)
        )


def _stored_account(item: object) -> BankAccount:
    if not isinstance(item, dict):
        raise InvalidBankSessionError
    values = [item.get(key) for key in ("uid", "iban", "name", "currency")]
    texts = [value for value in values if isinstance(value, str)]
    if len(texts) != len(values):
        raise InvalidBankSessionError
    uid, iban, name, currency = texts
    return BankAccount(external_uid=uid, iban=iban, name=name, currency=currency)
