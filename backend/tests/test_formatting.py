import pytest

from finsync.reports.formatting import format_money


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        (0, "PLN", "0.00 PLN"),
        (5, "PLN", "0.05 PLN"),
        (-4599, "PLN", "-45.99 PLN"),
        (123456, "EUR", "1234.56 EUR"),
    ],
)
def test_format_money_renders_amount_with_currency(
    amount: int, currency: str, expected: str
) -> None:
    result = format_money(amount, currency)

    assert result == expected
