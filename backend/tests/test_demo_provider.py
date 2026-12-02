from datetime import date

import pytest

from finsync.providers.base import (
    BankAccount,
    BankBalance,
    BankTransaction,
    UnknownAccountError,
)
from finsync.providers.demo import DemoProvider

TODAY = date(2026, 11, 30)
WINDOW_START = date(2026, 6, 1)

PLN = BankAccount(
    external_uid="demo-pln",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Konto osobiste",
    currency="PLN",
)
EUR = BankAccount(
    external_uid="demo-eur",
    iban="PL00 1234 5678 9012 3456 7890 5678",
    name="Konto walutowe EUR",
    currency="EUR",
)


def pln_tx(day: date, amount: int, description: str, counterparty: str) -> BankTransaction:
    return BankTransaction(
        external_id=None,
        booking_date=day,
        value_date=day,
        amount_minor=amount,
        currency="PLN",
        description=description,
        counterparty=counterparty,
    )


@pytest.fixture
def provider() -> DemoProvider:
    return DemoProvider(today=TODAY)


def test_provider_reports_demo_name(provider: DemoProvider) -> None:
    result = provider.name

    assert result == "demo"


def test_lists_pln_and_eur_accounts(provider: DemoProvider) -> None:
    result = provider.list_accounts()

    assert result == [PLN, EUR]


@pytest.mark.parametrize(
    "expected",
    [
        pln_tx(
            date(2026, 6, 1), -250000, "Czynsz za mieszkanie", "Spółdzielnia Mieszkaniowa Przykład"
        ),
        pln_tx(date(2026, 7, 10), 850000, "Wynagrodzenie", "ACME Sp. z o.o."),
        pln_tx(date(2026, 8, 5), -6000, "NETFLIX.COM", "Netflix International B.V."),
        pln_tx(date(2026, 9, 12), -2999, "SPOTIFY", "Spotify AB"),
        pln_tx(date(2026, 10, 15), -100000, "Przelew własny na konto EUR", "Jan Demo"),
        pln_tx(date(2026, 7, 18), 15999, "Zwrot - Zalando", "Zalando SE"),
    ],
)
def test_recurring_pln_transactions_appear_on_their_fixed_days(
    provider: DemoProvider, expected: BankTransaction
) -> None:
    result = provider.fetch_transactions(PLN, expected.booking_date, expected.booking_date)

    assert expected in result


@pytest.mark.parametrize("month", [6, 7, 8, 9, 10, 11])
def test_salary_is_paid_on_the_tenth_of_every_month_in_window(
    provider: DemoProvider, month: int
) -> None:
    payday = date(2026, month, 10)
    salary = pln_tx(payday, 850000, "Wynagrodzenie", "ACME Sp. z o.o.")

    result = provider.fetch_transactions(PLN, payday, payday)

    assert salary in result


def test_internal_transfer_arrives_on_eur_account_with_external_id(provider: DemoProvider) -> None:
    expected = BankTransaction(
        external_id="eur-transfer-2026-08-15",
        booking_date=date(2026, 8, 15),
        value_date=date(2026, 8, 15),
        amount_minor=23000,
        currency="EUR",
        description="Przelew własny z konta PLN",
        counterparty="Jan Demo",
    )

    result = provider.fetch_transactions(EUR, date(2026, 8, 15), date(2026, 8, 15))

    assert expected in result


def test_window_contains_two_identical_small_purchases_on_one_day(provider: DemoProvider) -> None:
    twin = pln_tx(date(2026, 7, 1), -599, "ZABKA Z1234 WARSZAWA", "Zabka Polska")

    result = provider.fetch_transactions(PLN, date(2026, 7, 1), date(2026, 7, 1))

    assert result.count(twin) == 2


def test_pln_transactions_cover_typical_polish_merchants(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert {t.counterparty for t in result} >= {
        "Jeronimo Martins Polska",
        "Lidl Polska",
        "Zabka Polska",
        "ORLEN S.A.",
        "PGE Obrót S.A.",
        "Netflix International B.V.",
        "Spotify AB",
        "ACME Sp. z o.o.",
        "Spółdzielnia Mieszkaniowa Przykład",
    }


def test_pln_transactions_have_no_external_ids(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert {t.external_id for t in result} == {None}


def test_eur_transactions_all_have_unique_external_ids(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(EUR, WINDOW_START, TODAY)

    assert None not in {t.external_id for t in result}
    assert len({t.external_id for t in result}) == len(result)


def test_transactions_are_returned_in_booking_date_order(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert [t.booking_date for t in result] == sorted(t.booking_date for t in result)


@pytest.mark.parametrize(
    ("date_from", "date_to"),
    [
        (date(2026, 5, 1), date(2026, 5, 31)),
        (date(2026, 12, 1), date(2026, 12, 31)),
    ],
)
def test_no_transactions_outside_six_month_window(
    provider: DemoProvider, date_from: date, date_to: date
) -> None:
    result = provider.fetch_transactions(PLN, date_from, date_to)

    assert result == []


def test_first_day_of_window_is_included(provider: DemoProvider) -> None:
    rent = pln_tx(
        WINDOW_START, -250000, "Czynsz za mieszkanie", "Spółdzielnia Mieszkaniowa Przykład"
    )

    result = provider.fetch_transactions(PLN, date(2026, 5, 1), WINDOW_START)

    assert rent in result


def test_split_ranges_return_the_same_transactions_as_one_range(provider: DemoProvider) -> None:
    first_half = provider.fetch_transactions(PLN, date(2026, 7, 1), date(2026, 7, 15))
    second_half = provider.fetch_transactions(PLN, date(2026, 7, 16), date(2026, 7, 31))

    result = provider.fetch_transactions(PLN, date(2026, 7, 1), date(2026, 7, 31))

    assert result == first_half + second_half


def test_same_seed_and_day_produce_identical_data() -> None:
    other = DemoProvider(today=TODAY)

    result = other.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert result == DemoProvider(today=TODAY).fetch_transactions(PLN, WINDOW_START, TODAY)


def test_different_seed_produces_different_data() -> None:
    other = DemoProvider(today=TODAY, seed=7)

    result = other.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert result != DemoProvider(today=TODAY).fetch_transactions(PLN, WINDOW_START, TODAY)


def test_reversed_date_range_is_rejected(provider: DemoProvider) -> None:
    with pytest.raises(ValueError, match=r"^date_from must not be after date_to\.$"):
        provider.fetch_transactions(PLN, date(2026, 7, 2), date(2026, 7, 1))


def test_unknown_account_is_rejected(provider: DemoProvider) -> None:
    stranger = BankAccount(external_uid="x", iban="PL00 0000", name="X", currency="PLN")

    with pytest.raises(UnknownAccountError, match=r"^Unknown account: x$"):
        provider.fetch_transactions(stranger, WINDOW_START, TODAY)


def test_unknown_account_balance_is_rejected(provider: DemoProvider) -> None:
    stranger = BankAccount(external_uid="x", iban="PL00 0000", name="X", currency="PLN")

    with pytest.raises(UnknownAccountError, match=r"^Unknown account: x$"):
        provider.fetch_balance(stranger)


@pytest.mark.parametrize(("account", "opening"), [(PLN, 1_250_000), (EUR, 50_000)])
def test_balance_equals_opening_balance_plus_all_transactions(
    provider: DemoProvider, account: BankAccount, opening: int
) -> None:
    movements = sum(
        t.amount_minor for t in provider.fetch_transactions(account, WINDOW_START, TODAY)
    )

    result = provider.fetch_balance(account)

    assert result == BankBalance(
        amount_minor=opening + movements, currency=account.currency, as_of=TODAY
    )


PLN_CATALOGUE = {
    "Czynsz za mieszkanie": ("Spółdzielnia Mieszkaniowa Przykład", -250000, -250000),
    "NETFLIX.COM": ("Netflix International B.V.", -6000, -6000),
    "Wynagrodzenie": ("ACME Sp. z o.o.", 850000, 850000),
    "SPOTIFY": ("Spotify AB", -2999, -2999),
    "Przelew własny na konto EUR": ("Jan Demo", -100000, -100000),
    "Zwrot - Zalando": ("Zalando SE", 15999, 15999),
    "PGE OBROT FAKTURA": ("PGE Obrót S.A.", -22000, -15000),
    "ORLEN STACJA NR 123": ("ORLEN S.A.", -32000, -18000),
    "BIEDRONKA 1234 WARSZAWA": ("Jeronimo Martins Polska", -18000, -1500),
    "LIDL WARSZAWA": ("Lidl Polska", -18000, -1500),
    "ZABKA Z1234 WARSZAWA": ("Zabka Polska", -2999, -499),
    "PIZZERIA DEMO": ("Pizzeria Demo", -12000, -4000),
}
EUR_CATALOGUE = {
    "Przelew własny z konta PLN": ("Jan Demo", 23000, 23000),
    "BOOKING.COM": ("Booking.com B.V.", -6000, -500),
}
SATURDAYS = {
    date(2026, 6, 6),
    date(2026, 6, 13),
    date(2026, 6, 20),
    date(2026, 6, 27),
    date(2026, 7, 4),
    date(2026, 7, 11),
    date(2026, 7, 18),
    date(2026, 7, 25),
    date(2026, 8, 1),
    date(2026, 8, 8),
    date(2026, 8, 15),
    date(2026, 8, 22),
    date(2026, 8, 29),
    date(2026, 9, 5),
    date(2026, 9, 12),
    date(2026, 9, 19),
    date(2026, 9, 26),
    date(2026, 10, 3),
    date(2026, 10, 10),
    date(2026, 10, 17),
    date(2026, 10, 24),
    date(2026, 10, 31),
    date(2026, 11, 7),
    date(2026, 11, 14),
    date(2026, 11, 21),
    date(2026, 11, 28),
}


@pytest.mark.parametrize(
    ("account", "catalogue"), [(PLN, PLN_CATALOGUE), (EUR, EUR_CATALOGUE)], ids=["pln", "eur"]
)
def test_window_uses_exactly_the_catalogue_descriptions(
    provider: DemoProvider, account: BankAccount, catalogue: dict[str, tuple[str, int, int]]
) -> None:
    result = provider.fetch_transactions(account, WINDOW_START, TODAY)

    assert {t.description for t in result} == set(catalogue)


@pytest.mark.parametrize(
    ("account", "catalogue"), [(PLN, PLN_CATALOGUE), (EUR, EUR_CATALOGUE)], ids=["pln", "eur"]
)
def test_every_transaction_matches_its_catalogue_counterparty_and_amount_range(
    provider: DemoProvider, account: BankAccount, catalogue: dict[str, tuple[str, int, int]]
) -> None:
    result = provider.fetch_transactions(account, WINDOW_START, TODAY)

    assert [
        t
        for t in result
        if not (
            catalogue.get(t.description, ("", 1, 0))[0] == t.counterparty
            and catalogue.get(t.description, ("", 1, 0))[1]
            <= t.amount_minor
            <= catalogue.get(t.description, ("", 1, 0))[2]
        )
    ] == []


@pytest.mark.parametrize("account", [PLN, EUR], ids=["pln", "eur"])
def test_every_transaction_is_marked_as_demo_in_raw_payload(
    provider: DemoProvider, account: BankAccount
) -> None:
    result = provider.fetch_transactions(account, WINDOW_START, TODAY)

    assert {tuple(t.raw.items()) for t in result} == {(("demo", True),)}


def test_fuel_is_bought_on_every_saturday_and_only_then(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert {t.booking_date for t in result if t.description == "ORLEN STACJA NR 123"} == SATURDAYS


def test_electricity_bill_arrives_on_twentieth_of_even_months(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert [t.booking_date for t in result if t.description == "PGE OBROT FAKTURA"] == [
        date(2026, 6, 20),
        date(2026, 8, 20),
        date(2026, 10, 20),
    ]


def test_refund_arrives_on_eighteenth_of_odd_months(provider: DemoProvider) -> None:
    result = provider.fetch_transactions(PLN, WINDOW_START, TODAY)

    assert [t.booking_date for t in result if t.description == "Zwrot - Zalando"] == [
        date(2026, 7, 18),
        date(2026, 9, 18),
        date(2026, 11, 18),
    ]


@pytest.mark.parametrize(
    ("account", "descriptions", "minimum", "maximum"),
    [
        (PLN, {"BIEDRONKA 1234 WARSZAWA", "LIDL WARSZAWA"}, 80, 140),
        (PLN, {"ZABKA Z1234 WARSZAWA"}, 30, 85),
        (PLN, {"PIZZERIA DEMO"}, 5, 30),
        (EUR, {"BOOKING.COM"}, 3, 20),
    ],
    ids=["groceries", "convenience-store", "pizzeria", "booking"],
)
def test_occasional_purchases_appear_on_a_plausible_share_of_days(
    provider: DemoProvider, account: BankAccount, descriptions: set[str], minimum: int, maximum: int
) -> None:
    result = provider.fetch_transactions(account, WINDOW_START, TODAY)

    assert minimum <= len([t for t in result if t.description in descriptions]) <= maximum


def test_last_day_of_window_is_included() -> None:
    provider = DemoProvider(today=date(2026, 12, 10))
    salary = pln_tx(date(2026, 12, 10), 850000, "Wynagrodzenie", "ACME Sp. z o.o.")

    result = provider.fetch_transactions(PLN, date(2026, 12, 10), date(2026, 12, 10))

    assert result.count(salary) == 1


def test_card_payment_ids_combine_booking_date_and_day_number_in_window(
    provider: DemoProvider,
) -> None:
    result = provider.fetch_transactions(EUR, WINDOW_START, TODAY)

    assert [
        t.external_id
        for t in result
        if t.description == "BOOKING.COM"
        and t.external_id
        != f"eur-card-{t.booking_date.isoformat()}-{(t.booking_date - WINDOW_START).days}"
    ] == []
