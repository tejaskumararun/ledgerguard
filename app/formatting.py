"""How money is read from forms, how a fee is previewed, and how money and
times are shown. inr and when are registered as Jinja filters in templating.py."""
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

PAISE = Decimal("0.01")
# Checked BEFORE Decimal(): Decimal also accepts 'NaN', 'Infinity', '1e3' and
# non-ASCII digits, none of which belong in a money form.
AMOUNT_RE = re.compile(r"[0-9]+(\.[0-9]{1,2})?")


def parse_amount(text: str, maximum: Decimal, too_large: str | None = None) -> Decimal:
    """Form text -> Decimal rupees, or ValueError with a message for the form.
    Accepts '1,000', '₹500' and '499.5'; refuses anything that is not a plain
    number with at most 2 decimals, zero, or more than `maximum` (with the
    message `too_large`, if given)."""
    cleaned = text.strip().removeprefix("₹").strip().replace(",", "")
    if not AMOUNT_RE.fullmatch(cleaned):
        raise ValueError("Enter an amount in rupees, like 500 or 499.50.")
    amount = Decimal(cleaned)
    if amount <= 0:
        raise ValueError("Enter an amount greater than zero.")
    if amount > maximum:
        raise ValueError(too_large or f"The most you can move at once is {inr(maximum)}.")
    return amount


def withdrawal_fee(amount: Decimal, percent: Decimal, minimum: Decimal,
                   maximum: Decimal) -> Decimal:
    """The fee sp_transfer will charge, for the preview only (the procedure
    charges it). Same arithmetic as the SQL:
        LEAST(max, GREATEST(min, ROUND(amount * percent / 100, 2)))
    MySQL's ROUND rounds a positive DECIMAL half up; Python's round() would
    round half to even (5.005 -> 5.00), so quantize with ROUND_HALF_UP."""
    fee = (amount * percent / 100).quantize(PAISE, rounding=ROUND_HALF_UP)
    return min(maximum, max(minimum, fee))


def inr(amount) -> str:
    """Rupees with Indian digit grouping: Decimal('100000') -> '₹1,00,000.00'.
    The last three digits group together, then every two. Negative amounts get
    a leading minus: '-₹1,005.00'. Floats are refused: money is never a float."""
    if amount is None:
        return ""
    if isinstance(amount, float):
        raise TypeError("money must be a Decimal, not a float")
    amount = Decimal(amount).quantize(PAISE, rounding=ROUND_HALF_UP)
    sign = "-" if amount < 0 else ""
    rupees, paise = f"{abs(amount):.2f}".split(".")
    head, groups = rupees[:-3], [rupees[-3:]]
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}₹{','.join(groups)}.{paise}"


def when(value: datetime | None) -> str:
    """A timestamp as stored by MySQL (server clock): '6 Oct 2026, 14:05'."""
    if value is None:
        return ""
    return f"{value.day} {value:%b %Y, %H:%M}"
