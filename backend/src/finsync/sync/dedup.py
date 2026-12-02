import hashlib
import hmac
import json
from collections import Counter
from collections.abc import Sequence

from finsync.providers.base import BankTransaction

HASH_VERSION = "tx-v1"
MASK_VISIBLE = 4


class InvalidIbanError(ValueError):
    def __init__(self) -> None:
        super().__init__(f"IBAN must have at least {MASK_VISIBLE} characters.")


def normalize_text(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _compact_iban(iban: str) -> str:
    return "".join(iban.split()).upper()


def hash_iban(iban: str, salt: str) -> str:
    return hmac.new(salt.encode(), _compact_iban(iban).encode(), hashlib.sha256).hexdigest()


def mask_iban(iban: str) -> str:
    compact = _compact_iban(iban)
    if len(compact) < MASK_VISIBLE:
        raise InvalidIbanError
    return "****" + compact[-MASK_VISIBLE:]


def _digest(parts: list[object]) -> str:
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def transaction_hashes(iban_hash: str, transactions: Sequence[BankTransaction]) -> list[str]:
    occurrences: Counter[tuple[object, ...]] = Counter()
    hashes: list[str] = []
    for transaction in transactions:
        if transaction.external_id is not None:
            hashes.append(_digest([HASH_VERSION, "ext", iban_hash, transaction.external_id]))
            continue
        base = (
            iban_hash,
            transaction.booking_date.isoformat(),
            transaction.amount_minor,
            transaction.currency,
            normalize_text(transaction.description),
            normalize_text(transaction.counterparty),
        )
        occurrences[base] += 1
        hashes.append(_digest([HASH_VERSION, "base", *base, occurrences[base]]))
    return hashes
