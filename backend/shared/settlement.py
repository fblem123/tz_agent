"""Cash settlement shared by confirmed stock and fund return calculations."""
from decimal import ROUND_HALF_UP, Decimal

MONEY_UNIT = Decimal("0.01")


def settled_cash(gross: Decimal, fee: Decimal, *, purchase: bool) -> Decimal:
    return -(gross + fee) if purchase else gross - fee


def round_money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_UNIT, rounding=ROUND_HALF_UP)
