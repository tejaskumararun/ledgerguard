"""How money and times are shown. Registered as Jinja filters in templating.py."""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

PAISE = Decimal("0.01")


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
