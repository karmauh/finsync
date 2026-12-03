import pytest

from finsync.reports.anonymize import anonymize


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Przelew na PL61109010140000071219812874 czynsz", "Przelew na [IBAN] czynsz"),
        ("PL61 1090 1014 0000 0712 1981 2874", "[IBAN]"),
        ("z rachunku pl61109010140000071219812874", "z rachunku [IBAN]"),
        ("DE89370400440532013000", "[IBAN]"),
        ("NO9386011117947", "[IBAN]"),
    ],
)
def test_iban_is_masked(text: str, expected: str) -> None:
    result = anonymize(text)

    assert result == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("61109010140000071219812874", "[ACCOUNT]"),
        ("Nr 61 1090 1014 0000 0712 1981 2874.", "Nr [ACCOUNT]."),
    ],
)
def test_domestic_account_number_is_masked(text: str, expected: str) -> None:
    result = anonymize(text)

    assert result == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4111111111111111", "[CARD]"),
        ("Karta 4111 1111 1111 1111", "Karta [CARD]"),
        ("4111-1111-1111-1111", "[CARD]"),
        ("411111******1111", "[CARD]"),
        ("4111 11XX XXXX 1111", "[CARD]"),
        ("4111111111111", "[CARD]"),
        ("4111111111111111111", "[CARD]"),
    ],
)
def test_card_number_is_masked(text: str, expected: str) -> None:
    result = anonymize(text)

    assert result == expected


@pytest.mark.parametrize(
    "text",
    [
        "6110901014000007121981287",
        "611090101400000712198128745",
        "411111111111",
        "41111111111111111111",
        "ŻABKA Z1234 WARSZAWA 15,99 PLN 2026-12-03",
        "",
    ],
)
def test_text_without_account_or_card_numbers_is_unchanged(text: str) -> None:
    result = anonymize(text)

    assert result == text


def test_every_number_in_one_text_is_masked() -> None:
    text = "PL61109010140000071219812874 / 61109010140000071219812874 / 4111111111111111"

    result = anonymize(text)

    assert result == "[IBAN] / [ACCOUNT] / [CARD]"
