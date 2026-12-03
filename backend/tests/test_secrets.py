import pytest

from finsync.providers.base import BankAccount
from finsync.secrets import (
    EmptySecretError,
    InvalidBankSessionError,
    SecretName,
    Secrets,
    StoredBankSession,
)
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


MAIN = BankAccount(
    external_uid="uid-1", iban="PL00123456789012345678901234", name="Konto 360", currency="PLN"
)
EURO = BankAccount(
    external_uid="uid-2", iban="PL00123456789012345678905678", name="Konto EUR", currency="EUR"
)
STORED_TWO_ACCOUNTS = (
    '{"session_id":"sess-1","accounts":['
    '{"uid":"uid-1","iban":"PL00123456789012345678901234","name":"Konto 360","currency":"PLN"},'
    '{"uid":"uid-2","iban":"PL00123456789012345678905678","name":"Konto EUR","currency":"EUR"}]}'
)


def test_bank_session_is_stored_as_compact_json_under_its_own_entry() -> None:
    store = InMemorySecretStore({SecretName.IBAN_HASH_SALT: "salt"})
    vault = Secrets(store)

    vault.save_bank_session("sess-1", [MAIN, EURO])

    assert store.values == {
        SecretName.IBAN_HASH_SALT: "salt",
        SecretName.EB_SESSION: STORED_TWO_ACCOUNTS,
    }


def test_bank_session_keeps_polish_characters_unescaped() -> None:
    store = InMemorySecretStore()
    vault = Secrets(store)
    savings = BankAccount(
        external_uid="uid-3", iban="PL001", name="Konto Oszczędnościowe", currency="PLN"
    )

    vault.save_bank_session("sess-1", [savings])

    assert store.values == {
        SecretName.EB_SESSION: (
            '{"session_id":"sess-1","accounts":[{"uid":"uid-3","iban":"PL001",'
            '"name":"Konto Oszczędnościowe","currency":"PLN"}]}'
        )
    }


def test_stored_bank_session_is_loaded_with_accounts_in_order() -> None:
    vault = Secrets(InMemorySecretStore({SecretName.EB_SESSION: STORED_TWO_ACCOUNTS}))

    result = vault.load_bank_session()

    assert result == StoredBankSession(session_id="sess-1", accounts=(MAIN, EURO))


def test_bank_session_without_accounts_round_trips() -> None:
    vault = Secrets(InMemorySecretStore())
    vault.save_bank_session("sess-1", [])

    result = vault.load_bank_session()

    assert result == StoredBankSession(session_id="sess-1", accounts=())


def test_saving_bank_session_replaces_previous_one() -> None:
    store = InMemorySecretStore({SecretName.EB_SESSION: STORED_TWO_ACCOUNTS})
    vault = Secrets(store)

    vault.save_bank_session("sess-2", [EURO])

    assert store.values == {
        SecretName.EB_SESSION: (
            '{"session_id":"sess-2","accounts":['
            '{"uid":"uid-2","iban":"PL00123456789012345678905678","name":"Konto EUR",'
            '"currency":"EUR"}]}'
        )
    }


def test_missing_bank_session_loads_as_none() -> None:
    vault = Secrets(InMemorySecretStore())

    result = vault.load_bank_session()

    assert result is None


@pytest.mark.parametrize(
    "stored",
    [
        "not json",
        "[]",
        '{"accounts":[]}',
        '{"session_id":1,"accounts":[]}',
        '{"session_id":"s"}',
        '{"session_id":"s","accounts":{}}',
        '{"session_id":"s","accounts":[{"uid":"u","iban":"PL00","name":"n"}]}',
        '{"session_id":"s","accounts":[{"uid":"u","iban":5,"name":"n","currency":"PLN"}]}',
        '{"session_id":"s","accounts":["u"]}',
    ],
    ids=[
        "not-json",
        "list",
        "no-session-id",
        "numeric-session-id",
        "no-accounts",
        "accounts-not-list",
        "account-without-currency",
        "numeric-iban",
        "account-not-object",
    ],
)
def test_malformed_bank_session_is_rejected_without_changing_store(stored: str) -> None:
    store = InMemorySecretStore({SecretName.EB_SESSION: stored})
    vault = Secrets(store)

    with pytest.raises(
        InvalidBankSessionError,
        match=r"^Stored bank session is invalid\. Run 'finsync connect' again\.$",
    ):
        vault.load_bank_session()
    assert store.values == {SecretName.EB_SESSION: stored}
