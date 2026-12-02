import random
from dataclasses import dataclass
from datetime import date, timedelta

from finsync.providers.base import (
    BankAccount,
    BankBalance,
    BankTransaction,
    UnknownAccountError,
)

DEMO_SEED = 42
DEMO_DAYS = 183
OWNER = "Jan Demo"

PLN_ACCOUNT = BankAccount(
    external_uid="demo-pln",
    iban="PL00 1234 5678 9012 3456 7890 1234",
    name="Konto osobiste",
    currency="PLN",
)
EUR_ACCOUNT = BankAccount(
    external_uid="demo-eur",
    iban="PL00 1234 5678 9012 3456 7890 5678",
    name="Konto walutowe EUR",
    currency="EUR",
)
OPENING_BALANCES = {PLN_ACCOUNT.external_uid: 1_250_000, EUR_ACCOUNT.external_uid: 50_000}

GROCERIES = (
    ("BIEDRONKA 1234 WARSZAWA", "Jeronimo Martins Polska"),
    ("LIDL WARSZAWA", "Lidl Polska"),
)
ZABKA = ("ZABKA Z1234 WARSZAWA", "Zabka Polska")
TWIN_PURCHASE_OFFSET_DAYS = 30


class InvalidDateRangeError(ValueError):
    def __init__(self) -> None:
        super().__init__("date_from must not be after date_to.")


@dataclass
class _Builder:
    rng: random.Random
    pln: list[BankTransaction]
    eur: list[BankTransaction]

    def add_pln(self, day: date, amount: int, description: str, counterparty: str) -> None:
        self.pln.append(
            BankTransaction(
                external_id=None,
                booking_date=day,
                value_date=day,
                amount_minor=amount,
                currency="PLN",
                description=description,
                counterparty=counterparty,
                raw={"demo": True},
            )
        )

    def add_eur(
        self, day: date, external_id: str, amount: int, description: str, counterparty: str
    ) -> None:
        self.eur.append(
            BankTransaction(
                external_id=external_id,
                booking_date=day,
                value_date=day,
                amount_minor=amount,
                currency="EUR",
                description=description,
                counterparty=counterparty,
                raw={"demo": True},
            )
        )

    def add_fixed(self, day: date) -> None:
        if day.day == 1:
            self.add_pln(day, -250000, "Czynsz za mieszkanie", "Spółdzielnia Mieszkaniowa Przykład")
        if day.day == 5:
            self.add_pln(day, -6000, "NETFLIX.COM", "Netflix International B.V.")
        if day.day == 10:
            self.add_pln(day, 850000, "Wynagrodzenie", "ACME Sp. z o.o.")
        if day.day == 12:
            self.add_pln(day, -2999, "SPOTIFY", "Spotify AB")
        if day.day == 15:
            self.add_pln(day, -100000, "Przelew własny na konto EUR", OWNER)
            self.add_eur(
                day, f"eur-transfer-{day.isoformat()}", 23000, "Przelew własny z konta PLN", OWNER
            )
        if day.day == 18 and day.month % 2 == 1:
            self.add_pln(day, 15999, "Zwrot - Zalando", "Zalando SE")
        if day.day == 20 and day.month % 2 == 0:
            self.add_pln(
                day, -self.rng.randint(15000, 22000), "PGE OBROT FAKTURA", "PGE Obrót S.A."
            )

    def add_random(self, day: date, index: int) -> None:
        if day.weekday() == 5:
            self.add_pln(day, -self.rng.randint(18000, 32000), "ORLEN STACJA NR 123", "ORLEN S.A.")
        if self.rng.random() < 0.6:
            description, counterparty = self.rng.choice(GROCERIES)
            self.add_pln(day, -self.rng.randint(1500, 18000), description, counterparty)
        if self.rng.random() < 0.3:
            self.add_pln(day, -self.rng.randint(499, 2999), *ZABKA)
        if self.rng.random() < 0.08:
            self.add_pln(day, -self.rng.randint(4000, 12000), "PIZZERIA DEMO", "Pizzeria Demo")
        if self.rng.random() < 0.05:
            self.add_eur(
                day,
                f"eur-card-{day.isoformat()}-{index}",
                -self.rng.randint(500, 6000),
                "BOOKING.COM",
                "Booking.com B.V.",
            )


def _generate(start: date, today: date, seed: int) -> dict[str, list[BankTransaction]]:
    builder = _Builder(rng=random.Random(seed), pln=[], eur=[])
    twin_day = start + timedelta(days=TWIN_PURCHASE_OFFSET_DAYS)
    for index in range((today - start).days + 1):
        day = start + timedelta(days=index)
        builder.add_fixed(day)
        if day == twin_day:
            builder.add_pln(day, -599, *ZABKA)
            builder.add_pln(day, -599, *ZABKA)
        builder.add_random(day, index)
    return {PLN_ACCOUNT.external_uid: builder.pln, EUR_ACCOUNT.external_uid: builder.eur}


class DemoProvider:
    def __init__(self, today: date, seed: int = DEMO_SEED) -> None:
        self._today = today
        start = today - timedelta(days=DEMO_DAYS - 1)
        self._transactions = _generate(start, today, seed)

    @property
    def name(self) -> str:
        return "demo"

    def list_accounts(self) -> list[BankAccount]:
        return [PLN_ACCOUNT, EUR_ACCOUNT]

    def _account_transactions(self, account: BankAccount) -> list[BankTransaction]:
        if account.external_uid not in self._transactions:
            raise UnknownAccountError(account.external_uid)
        return self._transactions[account.external_uid]

    def fetch_transactions(
        self, account: BankAccount, date_from: date, date_to: date
    ) -> list[BankTransaction]:
        if date_from > date_to:
            raise InvalidDateRangeError
        return [
            t for t in self._account_transactions(account) if date_from <= t.booking_date <= date_to
        ]

    def fetch_balance(self, account: BankAccount) -> BankBalance:
        movements = sum(t.amount_minor for t in self._account_transactions(account))
        return BankBalance(
            amount_minor=OPENING_BALANCES[account.external_uid] + movements,
            currency=account.currency,
            as_of=self._today,
        )
