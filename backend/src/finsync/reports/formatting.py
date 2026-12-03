def format_minor(amount_minor: int) -> str:
    sign = "-" if amount_minor < 0 else ""
    major, minor = divmod(abs(amount_minor), 100)
    return f"{sign}{major}.{minor:02d}"


def format_money(amount_minor: int, currency: str) -> str:
    return f"{format_minor(amount_minor)} {currency}"
