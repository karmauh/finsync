import secrets
from enum import StrEnum

import keyring
from keyring.errors import PasswordDeleteError

SERVICE_NAME = "finsync"


class SecretName(StrEnum):
    ANTHROPIC_API_KEY = "anthropic_api_key"
    IBAN_HASH_SALT = "iban_hash_salt"


def get_secret(name: SecretName) -> str | None:
    return keyring.get_password(SERVICE_NAME, name.value)


def set_secret(name: SecretName, value: str) -> None:
    if not value:
        raise ValueError("Secret value must not be empty.")
    keyring.set_password(SERVICE_NAME, name.value, value)


def delete_secret(name: SecretName) -> bool:
    try:
        keyring.delete_password(SERVICE_NAME, name.value)
    except PasswordDeleteError:
        return False
    return True


def get_anthropic_api_key() -> str | None:
    return get_secret(SecretName.ANTHROPIC_API_KEY)


def get_or_create_iban_salt() -> str:
    salt = get_secret(SecretName.IBAN_HASH_SALT)
    if salt is None:
        salt = secrets.token_hex(32)
        set_secret(SecretName.IBAN_HASH_SALT, salt)
    return salt
