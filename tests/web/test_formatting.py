"""The inr and when filters. Pure functions: no database needed."""
from datetime import datetime
from decimal import Decimal

import pytest

from app.formatting import inr, parse_amount, when, withdrawal_fee

MAX = Decimal("100000")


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


@pytest.mark.parametrize("amount, fee", [
    ("0.01", "5.00"),          # the floor
    ("1000", "5.00"),          # 0.5% is exactly the floor
    ("1001", "5.01"),          # 5.005 rounds half UP, as MySQL's ROUND does
    ("1000.99", "5.00"),       # 5.00495
    ("2000", "10.00"),
    ("3001", "15.01"),         # 15.005
    ("5000", "25.00"),         # 0.5% is exactly the cap
    ("100000", "25.00"),       # the cap
])
def test_withdrawal_fee_matches_the_sql(amount, fee):
    assert withdrawal_fee(Decimal(amount), Decimal("0.50"), Decimal("5.00"),
                          Decimal("25.00")) == Decimal(fee)


def test_pythons_round_would_get_the_half_paisa_wrong():
    # Why withdrawal_fee uses quantize(ROUND_HALF_UP): round() rounds half to even
    assert round(Decimal("5.005"), 2) == Decimal("5.00")


@pytest.mark.parametrize("text, amount", [
    ("500", Decimal("500")),
    ("499.5", Decimal("499.5")),
    ("0.01", Decimal("0.01")),
    (" 1,000 ", Decimal("1000")),
    ("₹2,500.75", Decimal("2500.75")),
    ("100000", Decimal("100000")),          # exactly the maximum is allowed
])
def test_parse_amount_accepts_plain_rupees(text, amount):
    assert parse_amount(text, MAX) == amount
    assert isinstance(parse_amount(text, MAX), Decimal)


@pytest.mark.parametrize("text, message", [
    ("", "Enter an amount in rupees"),
    ("abc", "Enter an amount in rupees"),
    ("-5", "Enter an amount in rupees"),
    ("10.005", "Enter an amount in rupees"),     # a third decimal place
    ("1e3", "Enter an amount in rupees"),        # Decimal() would accept these four
    ("NaN", "Enter an amount in rupees"),
    ("Infinity", "Enter an amount in rupees"),
    ("५००", "Enter an amount in rupees"),        # Devanagari digits
    ("0", "greater than zero"),
    ("0.00", "greater than zero"),
    ("100000.01", "₹1,00,000.00"),
])
def test_parse_amount_refuses_everything_else(text, message):
    with pytest.raises(ValueError, match=message):
        parse_amount(text, MAX)
