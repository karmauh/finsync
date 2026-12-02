import pytest

from finsync.secrets import (
    SecretName,
    delete_secret,
    get_anthropic_api_key,
    get_or_create_iban_salt,
    get_secret,
    set_secret,
)


def test_set_and_get_secret() -> None:
    set_secret(SecretName.ANTHROPIC_API_KEY, "test-value")
    assert get_secret(SecretName.ANTHROPIC_API_KEY) == "test-value"
    assert get_anthropic_api_key() == "test-value"


def test_missing_secret_returns_none() -> None:
    assert get_anthropic_api_key() is None


def test_empty_value_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        set_secret(SecretName.ANTHROPIC_API_KEY, "")


def test_delete_secret() -> None:
    set_secret(SecretName.ANTHROPIC_API_KEY, "test-value")
    assert delete_secret(SecretName.ANTHROPIC_API_KEY) is True
    assert delete_secret(SecretName.ANTHROPIC_API_KEY) is False
    assert get_anthropic_api_key() is None


def test_iban_salt_is_created_once() -> None:
    first = get_or_create_iban_salt()
    second = get_or_create_iban_salt()
    assert first == second
    assert len(first) == 64
