from datetime import date

import pytest

from finsync.providers.base import BankTransaction
from finsync.sync.dedup import (
    InvalidIbanError,
    hash_iban,
    mask_iban,
    normalize_text,
    transaction_hashes,
)

GOLDEN_IBAN_HASH = "2ef8fe4445e8a5180e36b0ee4433f3eb931dc34aed68055f340752245bfdb766"
GOLDEN_EXTERNAL = "04bbdcbb96d5441a28442f4d5bfff469e297be40641fcfda6f84d3382f250e8c"
GOLDEN_BASE_FIRST = "06c76a9a88d8e22f574fbc7dbc8104fec47e017579083148a7b951614bd8781a"
GOLDEN_BASE_SECOND = "03e3bd8c4784bcfa3b1d0f7e7016d84c4e0d47818ea11dd61826850b5ecbda0e"
GOLDEN_BASE_NO_COUNTERPARTY = "8c2bcd62a71e3ec9204cac1fa7e513783bc185d0ecd34583121ae5b09a6357aa"
GOLDEN_OTHER_AMOUNT = "b03e739b3dd98fac1e53d3162a4410c1ec0f03234607b9c94e016514ffceec37"
GOLDEN_BASE_NON_ASCII = "2b20b6b622c7e11714f177fb6e8989baecd7eec7abf16da98b1b316d5287765d"
GOLDEN_BASE_NEXT_DAY = "396ddd98c81532fd510294997f98792379adc30c40b266929a89bf3ef9de5003"


def make_tx(
    *,
    external_id: str | None = None,
    booking_date: date = date(2026, 11, 3),
    amount_minor: int = -599,
    currency: str = "PLN",
    description: str = "ZABKA Z1234",
    counterparty: str | None = "Zabka Polska",
) -> BankTransaction:
    return BankTransaction(
        external_id=external_id,
        booking_date=booking_date,
        value_date=None,
        amount_minor=amount_minor,
        currency=currency,
        description=description,
        counterparty=counterparty,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  ŻABKA   Z1234 ", "żabka z1234"),
        ("Lidl\tsp.\nz o.o.", "lidl sp. z o.o."),
        ("abc", "abc"),
        ("A", "a"),
        ("", ""),
        ("   ", ""),
        (None, ""),
    ],
)
def test_normalize_text_casefolds_trims_and_collapses_whitespace(
    value: str | None, expected: str
) -> None:
    result = normalize_text(value)

    assert result == expected


def test_hash_iban_is_hmac_sha256_of_compact_uppercase_iban() -> None:
    iban = "PL00 1234 5678 9012 3456 7890 1234"

    result = hash_iban(iban, "test-salt")

    assert result == GOLDEN_IBAN_HASH


def test_hash_iban_ignores_spacing_and_letter_case() -> None:
    iban = " pl00123456789012 3456 7890 1234 "

    result = hash_iban(iban, "test-salt")

    assert result == GOLDEN_IBAN_HASH


def test_hash_iban_depends_on_salt() -> None:
    iban = "PL00 1234 5678 9012 3456 7890 1234"

    result = hash_iban(iban, "other-salt")

    assert result != GOLDEN_IBAN_HASH


@pytest.mark.parametrize(
    ("iban", "expected"),
    [
        ("PL00 1234 5678 9012 3456 7890 1234", "****1234"),
        ("pl00 1234 5678 9012 3456 7890 12ab", "****12AB"),
        ("1234", "****1234"),
        ("12 34", "****1234"),
    ],
)
def test_mask_iban_keeps_only_last_four_characters(iban: str, expected: str) -> None:
    result = mask_iban(iban)

    assert result == expected


@pytest.mark.parametrize("iban", ["123", "", "  12 "])
def test_mask_iban_rejects_values_shorter_than_four_characters(iban: str) -> None:
    with pytest.raises(InvalidIbanError, match="at least 4"):
        mask_iban(iban)


def test_hash_of_transaction_with_external_id_uses_only_account_and_external_id() -> None:
    transactions = [make_tx(external_id="E-1")]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_EXTERNAL]


def test_external_id_hash_ignores_changes_in_other_fields() -> None:
    transactions = [
        make_tx(external_id="E-1", amount_minor=-100, description="PENDING TEXT", counterparty=None)
    ]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_EXTERNAL]


def test_hash_without_external_id_uses_normalized_fields_and_first_occurrence() -> None:
    transactions = [make_tx()]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_BASE_FIRST]


def test_hash_without_external_id_is_insensitive_to_text_formatting() -> None:
    transactions = [make_tx(description="  zabka   Z1234", counterparty="ZABKA POLSKA ")]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_BASE_FIRST]


def test_missing_counterparty_is_hashed_as_empty_text() -> None:
    transactions = [make_tx(counterparty=None)]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_BASE_NO_COUNTERPARTY]


def test_identical_transactions_on_same_day_get_consecutive_occurrence_numbers() -> None:
    transactions = [make_tx(), make_tx()]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_BASE_FIRST, GOLDEN_BASE_SECOND]


def test_occurrence_numbers_are_counted_separately_per_identical_group() -> None:
    other = make_tx(amount_minor=-1299)
    transactions = [make_tx(), other, make_tx()]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_BASE_FIRST, GOLDEN_OTHER_AMOUNT, GOLDEN_BASE_SECOND]


def test_transactions_with_external_id_do_not_consume_occurrence_numbers() -> None:
    transactions = [make_tx(external_id="E-1"), make_tx()]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_EXTERNAL, GOLDEN_BASE_FIRST]


def test_reordering_distinct_transactions_keeps_their_hashes() -> None:
    first = make_tx()
    second = make_tx(booking_date=date(2026, 11, 4))

    result = transaction_hashes("acc", [second, first])

    assert result == [GOLDEN_BASE_NEXT_DAY, GOLDEN_BASE_FIRST]


@pytest.mark.parametrize(
    "changed",
    [
        make_tx(booking_date=date(2026, 11, 4)),
        make_tx(amount_minor=-600),
        make_tx(currency="EUR"),
        make_tx(description="ZABKA Z9999"),
        make_tx(counterparty="Lidl"),
    ],
)
def test_any_business_field_change_produces_different_hash(changed: BankTransaction) -> None:
    transactions = [changed]

    result = transaction_hashes("acc", transactions)

    assert result != [GOLDEN_BASE_FIRST]


def test_same_transaction_on_different_account_produces_different_hash() -> None:
    transactions = [make_tx()]

    result = transaction_hashes("other-account", transactions)

    assert result != [GOLDEN_BASE_FIRST]


def test_value_date_does_not_affect_hash() -> None:
    tx = BankTransaction(
        external_id=None,
        booking_date=date(2026, 11, 3),
        value_date=date(2026, 11, 1),
        amount_minor=-599,
        currency="PLN",
        description="ZABKA Z1234",
        counterparty="Zabka Polska",
    )

    result = transaction_hashes("acc", [tx])

    assert result == [GOLDEN_BASE_FIRST]


def test_empty_batch_produces_no_hashes() -> None:
    result = transaction_hashes("acc", [])

    assert result == []


def test_non_ascii_text_is_hashed_as_utf8_without_escaping() -> None:
    transactions = [make_tx(description="ŻABKA Z1234")]

    result = transaction_hashes("acc", transactions)

    assert result == [GOLDEN_BASE_NON_ASCII]
