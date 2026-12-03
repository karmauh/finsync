import json
from datetime import date
from pathlib import Path

import pytest

from finsync.providers.base import BankAccount, BankBalance, BankTransaction
from finsync.providers.enable_banking.mapper import (
    MappingError,
    map_account,
    map_balance,
    map_transactions,
    parse_amount_minor,
)

FIXTURES = Path(__file__).parent / "fixtures" / "enable_banking"
TODAY = date(2026, 11, 30)


def load_page() -> list[dict[str, object]]:
    page: dict[str, list[dict[str, object]]] = json.loads(
        (FIXTURES / "transactions_page.json").read_text(encoding="utf-8")
    )
    return page["transactions"]


def booked(**overrides: object) -> dict[str, object]:
    item: dict[str, object] = {
        "entry_reference": "REF-1",
        "transaction_amount": {"currency": "PLN", "amount": "10.00"},
        "credit_debit_indicator": "DBIT",
        "status": "BOOK",
        "booking_date": "2026-11-03",
    }
    item.update(overrides)
    return item


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("12.34", 1234),
        ("12", 1200),
        ("0.5", 50),
        ("0.01", 1),
        ("0", 0),
        ("12.340", 1234),
        ("-12.34", -1234),
        ("1234567.89", 123456789),
    ],
)
def test_amount_text_is_converted_to_minor_units(amount: str, expected: int) -> None:
    result = parse_amount_minor(amount)

    assert result == expected


def test_amount_with_more_than_two_significant_decimals_is_rejected() -> None:
    with pytest.raises(MappingError, match=r"^Amount has more than 2 decimal places: 12\.345$"):
        parse_amount_minor("12.345")


@pytest.mark.parametrize("amount", ["", "abc", "1,00", "1.2.3", "NaN", "Infinity"])
def test_amount_that_is_not_a_plain_decimal_is_rejected(amount: str) -> None:
    with pytest.raises(MappingError, match=rf"^Invalid amount: '{amount}'$"):
        parse_amount_minor(amount)


def test_only_booked_transactions_are_mapped_with_signed_amounts() -> None:
    items = load_page()

    result = map_transactions(items)

    assert result == [
        BankTransaction(
            external_id="REF-0001",
            booking_date=date(2026, 11, 3),
            value_date=date(2026, 11, 2),
            amount_minor=-599,
            currency="PLN",
            description="ZABKA Z1234 WARSZAWA",
            counterparty="Zabka Polska",
        ),
        BankTransaction(
            external_id=None,
            booking_date=date(2026, 11, 10),
            value_date=None,
            amount_minor=850000,
            currency="PLN",
            description="Wynagrodzenie",
            counterparty="ACME Sp. z o.o.",
        ),
        BankTransaction(
            external_id=None,
            booking_date=date(2026, 11, 13),
            value_date=None,
            amount_minor=-250,
            currency="PLN",
            description="",
            counterparty=None,
        ),
    ]


def test_mapped_transaction_keeps_original_item_as_raw_payload() -> None:
    items = load_page()

    result = map_transactions(items)

    assert [t.raw for t in result] == [items[0], items[1], items[3]]


def test_empty_page_gives_no_transactions() -> None:
    result = map_transactions([])

    assert result == []


@pytest.mark.parametrize(
    ("amount", "indicator", "expected"),
    [
        ("5.99", "DBIT", -599),
        ("-5.99", "DBIT", -599),
        ("5.99", "CRDT", 599),
        ("-5.99", "CRDT", 599),
    ],
)
def test_sign_follows_credit_debit_indicator_regardless_of_amount_sign(
    amount: str, indicator: str, expected: int
) -> None:
    item = booked(
        transaction_amount={"currency": "PLN", "amount": amount}, credit_debit_indicator=indicator
    )

    result = map_transactions([item])

    assert [t.amount_minor for t in result] == [expected]


@pytest.mark.parametrize(
    ("indicator", "creditor", "debtor", "expected"),
    [
        ("DBIT", {"name": "Sklep"}, {"name": "Jan Demo"}, "Sklep"),
        ("CRDT", {"name": "Jan Demo"}, {"name": "Pracodawca"}, "Pracodawca"),
        ("DBIT", None, {"name": "Jan Demo"}, None),
        ("DBIT", {"name": None}, None, None),
    ],
    ids=["debit-creditor", "credit-debtor", "no-creditor", "creditor-without-name"],
)
def test_counterparty_is_the_other_side_of_the_transaction(
    indicator: str, creditor: object, debtor: object, expected: str | None
) -> None:
    item = booked(credit_debit_indicator=indicator, creditor=creditor, debtor=debtor)

    result = map_transactions([item])

    assert [t.counterparty for t in result] == [expected]


@pytest.mark.parametrize(
    ("remittance", "expected"),
    [
        (["  ZABKA  ", "WARSZAWA "], "ZABKA WARSZAWA"),
        (["Jedna linia"], "Jedna linia"),
        (["A", "   ", "B"], "A B"),
        ([], ""),
        (None, ""),
    ],
)
def test_description_joins_remittance_lines_with_single_spaces(
    remittance: object, expected: str
) -> None:
    item = booked(remittance_information=remittance)

    result = map_transactions([item])

    assert [t.description for t in result] == [expected]


def test_booked_transaction_without_booking_date_is_rejected() -> None:
    item = booked(booking_date=None)

    with pytest.raises(MappingError, match=r"^Booked transaction has no booking_date\.$"):
        map_transactions([item])


def test_unknown_credit_debit_indicator_is_rejected() -> None:
    item = booked(credit_debit_indicator="XXXX")

    with pytest.raises(MappingError, match=r"^Unknown credit_debit_indicator: 'XXXX'$"):
        map_transactions([item])


@pytest.mark.parametrize(
    ("extra", "expected_name"),
    [
        ({"details": "Konto 360", "product": "Konto Osobiste"}, "Konto 360"),
        ({"product": "Konto Osobiste"}, "Konto Osobiste"),
        ({}, ""),
    ],
    ids=["details", "product", "none"],
)
def test_account_is_mapped_with_session_uid_iban_and_label(
    extra: dict[str, object], expected_name: str
) -> None:
    data: dict[str, object] = {
        "uid": "0f0e0d0c-0000-4000-8000-000000000001",
        "account_id": {"iban": "PL00123456789012345678901234"},
        "currency": "PLN",
        "name": "Jan Demo",
        **extra,
    }

    result = map_account(data)

    assert result == BankAccount(
        external_uid="0f0e0d0c-0000-4000-8000-000000000001",
        iban="PL00123456789012345678901234",
        name=expected_name,
        currency="PLN",
    )


@pytest.mark.parametrize("account_id", [None, {}, {"iban": ""}], ids=["missing", "empty", "blank"])
def test_account_without_iban_is_rejected(account_id: object) -> None:
    data = {"uid": "uid-1", "account_id": account_id, "currency": "PLN"}

    with pytest.raises(MappingError, match=r"^Account uid-1 has no IBAN\.$"):
        map_account(data)


def balance(balance_type: str, amount: str, reference_date: str | None = None) -> dict[str, object]:
    return {
        "name": balance_type,
        "balance_amount": {"currency": "PLN", "amount": amount},
        "balance_type": balance_type,
        "reference_date": reference_date,
    }


@pytest.mark.parametrize(
    ("balances", "expected_amount"),
    [
        ([balance("CLAV", "100.00"), balance("CLBD", "90.00")], 9000),
        ([balance("ITAV", "80.00"), balance("ITBD", "70.00")], 7000),
        ([balance("XPCD", "60.00"), balance("ITAV", "50.00")], 5000),
        ([balance("OTHR", "1.00"), balance("XPCD", "40.00")], 4000),
    ],
    ids=["closing-booked", "interim-booked", "interim-available", "expected"],
)
def test_balance_type_is_chosen_by_preference_order(
    balances: list[dict[str, object]], expected_amount: int
) -> None:
    result = map_balance(balances, TODAY)

    assert result.amount_minor == expected_amount


def test_balance_keeps_sign_currency_and_reference_date() -> None:
    balances = [balance("CLBD", "-12.34", "2026-11-29")]

    result = map_balance(balances, TODAY)

    assert result == BankBalance(amount_minor=-1234, currency="PLN", as_of=date(2026, 11, 29))


def test_balance_without_reference_date_is_dated_today() -> None:
    balances = [balance("CLBD", "1.00")]

    result = map_balance(balances, TODAY)

    assert result == BankBalance(amount_minor=100, currency="PLN", as_of=TODAY)


@pytest.mark.parametrize(
    ("balances", "message"),
    [
        ([], r"^No supported balance type in response: none\.$"),
        (
            [balance("OTHR", "1.00"), balance("PRCD", "2.00")],
            r"^No supported balance type in response: OTHR, PRCD\.$",
        ),
    ],
    ids=["empty", "unsupported"],
)
def test_balances_without_supported_type_are_rejected(
    balances: list[dict[str, object]], message: str
) -> None:
    with pytest.raises(MappingError, match=message):
        map_balance(balances, TODAY)


@pytest.mark.parametrize(
    ("indicator", "accounts", "expected"),
    [
        (
            "DBIT",
            {
                "creditor_account": {"iban": "PL00111122223333444455556666"},
                "debtor_account": {"iban": "PL00999988887777666655554444"},
            },
            "PL00111122223333444455556666",
        ),
        (
            "CRDT",
            {
                "creditor_account": {"iban": "PL00111122223333444455556666"},
                "debtor_account": {
                    "other": {
                        "identification": "PL00999988887777666655554444",
                        "scheme_name": "BBAN",
                    }
                },
            },
            "PL00999988887777666655554444",
        ),
        ("DBIT", {"debtor_account": {"iban": "PL00999988887777666655554444"}}, None),
        ("DBIT", {"creditor_account": {"other": {"scheme_name": "BBAN"}}}, None),
        ("CRDT", {}, None),
    ],
)
def test_counterparty_account_is_the_account_on_the_other_side(
    indicator: str, accounts: dict[str, object], expected: str | None
) -> None:
    item = booked(credit_debit_indicator=indicator, **accounts)

    result = map_transactions([item])

    assert [t.counterparty_account for t in result] == [expected]
