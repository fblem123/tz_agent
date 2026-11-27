"""Fund return from dated confirmed statements and two actual unit NAVs."""
import math
from collections import Counter
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext

from features.portfolio.schemas import FundPeriodInput


def nav_date(value):
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def nav_pair(quote):
    end = nav_date(quote.get("nav_date"))
    start = nav_date(quote.get("previous_nav_date"))
    current, previous = quote.get("nav"), quote.get("previous_nav")
    if end is None or start is None or start >= end:
        return None
    if not all(isinstance(value, (int, float)) and math.isfinite(value) and 1e-12 <= value <= 1e12
               for value in (current, previous)):
        return None
    return end, start, Decimal(str(current)), Decimal(str(previous))


def covers_ledger(data, actions):
    if "dividend" in actions:
        return False
    counts = Counter(item.action for item in data.flows)
    return actions.count("buy") <= counts["subscription"] and actions.count("sell") <= counts["redemption"]


def daily_profit(evidence, quote, actions=()):
    if evidence is None or not (pair := nav_pair(quote)):
        return None
    end, start, current, previous = pair
    if (end, start, current, previous) != (
        evidence.nav_date, evidence.previous_nav_date, Decimal(evidence.nav), Decimal(evidence.previous_nav),
    ):
        return None
    data = FundPeriodInput.model_validate(evidence.evidence)
    if not covers_ledger(data, actions):
        return None
    with localcontext() as context:
        context.prec = 64
        if data.basis == "opening_amount":
            profit = data.amount * (current / previous - 1)
        elif data.basis == "closing_amount":
            profit = data.amount * (1 - previous / current)
        else:
            profit = data.closing_shares * current - data.opening_shares * previous
            for flow in data.flows:
                if flow.action == "subscription":
                    profit -= flow.amount + flow.fee
                else:
                    profit += flow.amount - flow.fee
        return float(profit.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
