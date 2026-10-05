"""The inr and when filters. Pure functions: no database needed."""
from datetime import datetime
from decimal import Decimal

import pytest

from app.formatting import inr, when


@pytest.mark.parametrize("amount, shown", [
    (Decimal("0"), "₹0.00"),
    (Decimal("5"), "₹5.00"),
    (Decimal("999.99"), "₹999.99"),
    (Decimal("1000"), "₹1,000.00"),
    (Decimal("5645.00"), "₹5,645.00"),
    (Decimal("100000"), "₹1,00,000.00"),
    (Decimal("123456789.5"), "₹12,34,56,789.50"),
    (Decimal("-1005.00"), "-₹1,005.00"),
    (Decimal("-100000"), "-₹1,00,000.00"),
    (Decimal("0.005"), "₹0.01"),            # rounds half up, like the fee
    (25000, "₹25,000.00"),                  # an int is exact, so it is allowed
])
def test_inr_uses_indian_grouping(amount, shown):
    assert inr(amount) == shown


def test_inr_refuses_floats():
    with pytest.raises(TypeError):
        inr(0.1 + 0.2)


def test_inr_shows_nothing_for_none():
    assert inr(None) == ""


def test_when_drops_the_leading_zero_of_the_day():
    assert when(datetime(2026, 10, 6, 14, 5, 30)) == "6 Oct 2026, 14:05"
