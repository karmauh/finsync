import secrets
from collections.abc import Callable
from enum import StrEnum
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError

SERVICE_NAME = "finsync"
IBAN_SALT_BYTES = 32


class SecretName(StrEnum):
    ANTHROPIC_API_KEY = "anthropic_api_key"
    IBAN_HASH_SALT = "iban_hash_salt"


class EmptySecretError(ValueError):
    def __init__(self, name: SecretName) -> None:
        super().__init__(f"Secret {name.value} must not be empty.")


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
