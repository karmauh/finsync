import pytest

from finsync.secrets import EmptySecretError, SecretName, Secrets
from tests.fakes import InMemorySecretStore, fixed_token


def test_set_stores_value_under_given_name() -> None:
    store = InMemorySecretStore()
    vault = Secrets(store)

    vault.set(SecretName.ANTHROPIC_API_KEY, "sk-test")

    assert store.values == {SecretName.ANTHROPIC_API_KEY: "sk-test"}


def test_set_overwrites_existing_value() -> None:
    store = InMemorySecretStore({SecretName.ANTHROPIC_API_KEY: "old"})
    vault = Secrets(store)

    vault.set(SecretName.ANTHROPIC_API_KEY, "new")

    assert store.values == {SecretName.ANTHROPIC_API_KEY: "new"}


@pytest.mark.parametrize("value", ["", " ", "\t\n"])
def test_set_rejects_blank_value_without_changing_store(value: str) -> None:
    store = InMemorySecretStore({SecretName.ANTHROPIC_API_KEY: "old"})
    vault = Secrets(store)

    with pytest.raises(EmptySecretError, match=r"^Secret anthropic_api_key must not be empty\.$"):
        vault.set(SecretName.ANTHROPIC_API_KEY, value)

    assert store.values == {SecretName.ANTHROPIC_API_KEY: "old"}


def test_set_accepts_single_character_value() -> None:
    store = InMemorySecretStore()
    vault = Secrets(store)

    vault.set(SecretName.ANTHROPIC_API_KEY, "x")

    assert store.values == {SecretName.ANTHROPIC_API_KEY: "x"}


def test_get_returns_stored_value() -> None:
    vault = Secrets(InMemorySecretStore({SecretName.IBAN_HASH_SALT: "salt"}))

    result = vault.get(SecretName.IBAN_HASH_SALT)

    assert result == "salt"


def test_get_returns_none_for_missing_secret() -> None:
    vault = Secrets(InMemorySecretStore())

    result = vault.get(SecretName.IBAN_HASH_SALT)

    assert result is None


def test_delete_removes_existing_secret_and_reports_true() -> None:
    store = InMemorySecretStore(
        {SecretName.ANTHROPIC_API_KEY: "sk-test", SecretName.IBAN_HASH_SALT: "salt"}
    )
    vault = Secrets(store)

    result = vault.delete(SecretName.ANTHROPIC_API_KEY)

    assert result is True
    assert store.values == {SecretName.IBAN_HASH_SALT: "salt"}


def test_delete_of_missing_secret_reports_false_and_keeps_store() -> None:
    store = InMemorySecretStore({SecretName.IBAN_HASH_SALT: "salt"})
    vault = Secrets(store)

    result = vault.delete(SecretName.ANTHROPIC_API_KEY)

    assert result is False
    assert store.values == {SecretName.IBAN_HASH_SALT: "salt"}


def test_anthropic_api_key_reads_only_its_own_entry() -> None:
    vault = Secrets(
        InMemorySecretStore(
            {SecretName.ANTHROPIC_API_KEY: "sk-test", SecretName.IBAN_HASH_SALT: "salt"}
        )
    )

    result = vault.anthropic_api_key()

    assert result == "sk-test"


def test_anthropic_api_key_is_none_when_not_configured() -> None:
    vault = Secrets(InMemorySecretStore({SecretName.IBAN_HASH_SALT: "salt"}))

    result = vault.anthropic_api_key()

    assert result is None


def test_iban_salt_is_generated_from_32_random_bytes_and_persisted() -> None:
    store = InMemorySecretStore()
    vault = Secrets(store, token_factory=fixed_token)

    result = vault.get_or_create_iban_salt()

    expected = "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
    assert result == expected
    assert store.values == {SecretName.IBAN_HASH_SALT: expected}


def test_existing_iban_salt_is_returned_and_never_regenerated() -> None:
    store = InMemorySecretStore({SecretName.IBAN_HASH_SALT: "existing-salt"})
    vault = Secrets(store, token_factory=fixed_token)

    result = vault.get_or_create_iban_salt()

    assert result == "existing-salt"
    assert store.values == {SecretName.IBAN_HASH_SALT: "existing-salt"}
