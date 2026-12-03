import re
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal

from finsync.providers.base import BankAccount, BankBalance, BankTransaction

BALANCE_TYPE_PREFERENCE = ("CLBD", "ITBD", "CLAV", "ITAV", "XPCD")
BOOKED_STATUS = "BOOK"
DEBIT = "DBIT"
CREDIT = "CRDT"
MINOR_UNITS = 100
AMOUNT_PATTERN = re.compile(r"-?\d+(\.\d+)?")


class MappingError(ValueError):
    pass


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def parse_amount_minor(amount: str) -> int:
    if AMOUNT_PATTERN.fullmatch(amount) is None:
        raise MappingError(f"Invalid amount: {amount!r}")
    minor = Decimal(amount) * MINOR_UNITS
    if minor != minor.to_integral_value():
        raise MappingError(f"Amount has more than 2 decimal places: {amount}")
    return int(minor)


def _amount_of(data: Mapping[str, object]) -> tuple[int, str]:
    amount = _mapping(data)
    return parse_amount_minor(str(amount.get("amount"))), str(amount.get("currency"))


def map_account(data: Mapping[str, object]) -> BankAccount:
    uid = str(data.get("uid"))
    iban = _text(_mapping(data.get("account_id")).get("iban"))
    if iban is None:
        raise MappingError(f"Account {uid} has no IBAN.")
    return BankAccount(
        external_uid=uid,
        iban=iban,
        name=_text(data.get("details")) or _text(data.get("product")) or "",
        currency=str(data.get("currency")),
    )


def _description(lines: object) -> str:
    if not isinstance(lines, list):
        return ""
    return " ".join(line.strip() for line in lines if isinstance(line, str) and line.strip())


def _map_transaction(item: Mapping[str, object]) -> BankTransaction:
    indicator = item.get("credit_debit_indicator")
    if indicator not in (DEBIT, CREDIT):
        raise MappingError(f"Unknown credit_debit_indicator: {indicator!r}")
    booking_date = _text(item.get("booking_date"))
    if booking_date is None:
        raise MappingError("Booked transaction has no booking_date.")
    value_date = _text(item.get("value_date"))
    amount, currency = _amount_of(_mapping(item.get("transaction_amount")))
    counterparty = _mapping(item.get("creditor" if indicator == DEBIT else "debtor"))
    account = _mapping(item.get("creditor_account" if indicator == DEBIT else "debtor_account"))
    return BankTransaction(
        external_id=_text(item.get("entry_reference")),
        booking_date=date.fromisoformat(booking_date),
        value_date=date.fromisoformat(value_date) if value_date is not None else None,
        amount_minor=-abs(amount) if indicator == DEBIT else abs(amount),
        currency=currency,
        description=_description(item.get("remittance_information")),
        counterparty=_text(counterparty.get("name")),
        raw=item,
        counterparty_account=_text(account.get("iban"))
        or _text(_mapping(account.get("other")).get("identification")),
    )


def map_transactions(items: Sequence[Mapping[str, object]]) -> list[BankTransaction]:
    return [_map_transaction(item) for item in items if item.get("status") == BOOKED_STATUS]


def map_balance(balances: Sequence[Mapping[str, object]], today: date) -> BankBalance:
    by_type: dict[str, Mapping[str, object]] = {}
    for entry in balances:
        by_type.setdefault(str(entry.get("balance_type")), entry)
    chosen = next((by_type[name] for name in BALANCE_TYPE_PREFERENCE if name in by_type), None)
    if chosen is None:
        found = ", ".join(by_type) or "none"
        raise MappingError(f"No supported balance type in response: {found}.")
    amount, currency = _amount_of(_mapping(chosen.get("balance_amount")))
    reference_date = _text(chosen.get("reference_date"))
    return BankBalance(
        amount_minor=amount,
        currency=currency,
        as_of=date.fromisoformat(reference_date) if reference_date is not None else today,
    )
