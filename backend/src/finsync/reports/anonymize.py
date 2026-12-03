import re

IBAN_MASK = "[IBAN]"
ACCOUNT_MASK = "[ACCOUNT]"
CARD_MASK = "[CARD]"

_IBAN = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,3})?)\b",
    re.IGNORECASE,
)
_ACCOUNT = re.compile(r"\b\d{2}(?: ?\d{4}){6}\b")
_CARD = re.compile(
    r"\b\d{4}[\dX*]{5,11}\d{4}\b|\b\d{4}(?:[ -][\dX*]{4}){2}[ -]\d{4}\b", re.IGNORECASE
)


def anonymize(text: str) -> str:
    masked = _IBAN.sub(IBAN_MASK, text)
    masked = _ACCOUNT.sub(ACCOUNT_MASK, masked)
    return _CARD.sub(CARD_MASK, masked)
