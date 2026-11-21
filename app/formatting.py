import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

PAISE = Decimal("0.01")
AMOUNT_RE = re.compile(r"[0-9]+(\.[0-9]{1,2})?")
# commas only as thousands separators: 1,500 / 15,000 / 1,00,000 / 100,000
GROUPED_RE = re.compile(r"[0-9]{1,3}(,[0-9]{3})+|[0-9]{1,2}(,[0-9]{2})*,[0-9]{3}")


def parse_amount(text: str, maximum: Decimal) -> Decimal:
    cleaned = text.strip().removeprefix("₹").strip()
    rupees = cleaned.split(".")[0]
    if "," in rupees and not GROUPED_RE.fullmatch(rupees):
        raise ValueError("Use a dot for paise, like 1500.50. Commas only go between thousands, like 1,500.")
    cleaned = cleaned.replace(",", "")
    if not AMOUNT_RE.fullmatch(cleaned):
        raise ValueError("Enter an amount in rupees, like 500 or 499.50.")
    amount = Decimal(cleaned)
    if amount <= 0:
        raise ValueError("Enter an amount greater than zero.")
    if amount > maximum:
        raise ValueError(f"The most you can enter is {inr(maximum)}.")
    return amount


def inr(amount) -> str:
    # Indian grouping: 100000 -> ₹1,00,000.00
    if amount is None:
        return ""
    amount = Decimal(amount).quantize(PAISE, rounding=ROUND_HALF_UP)
    sign = "-" if amount < 0 else ""
    rupees, paise = f"{abs(amount):.2f}".split(".")
    head, groups = rupees[:-3], [rupees[-3:]]
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{sign}₹{','.join(groups)}.{paise}"


def when(value: datetime | None) -> str:
    if value is None:
        return ""
    return f"{value.day} {value:%b %Y, %H:%M}"
