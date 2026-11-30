"""Stock day P&L with dated opening evidence and synchronized executions."""
import hashlib
import json
from decimal import Decimal, InvalidOperation, localcontext

from shared.settlement import round_money, settled_cash


def decimal_value(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and 0 <= number <= 10**16 else None


def trade_digest(trades):
    fields = ("id", "sync_portfolio", "action", "shares", "price", "amount", "fee")
    values = [[getattr(row, field) for field in fields] for row in trades]
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def calculate_day(opening, current_shares, price, previous_close, trades, include_cash_dividends):
    with localcontext() as context:
        context.prec = 50
        return _calculate(opening, current_shares, price, previous_close, trades, include_cash_dividends)


def _calculate(opening, current_shares, price, previous_close, trades, include_cash_dividends):
    closing = decimal_value(current_shares)
    latest = decimal_value(price)
    previous = decimal_value(previous_close)
    if closing is None or not latest or not previous:
        return None
    balance = opening
    cash = Decimal(0)
    for trade in trades:
        fee = decimal_value(trade.fee)
        if not trade.sync_portfolio or fee is None:
            return None
        if trade.action == "dividend":
            amount = decimal_value(trade.amount)
            if not include_cash_dividends or amount is None or amount < fee:
                return None
            cash += settled_cash(amount, fee, purchase=False)
        elif trade.action in ("buy", "sell"):
            shares = decimal_value(trade.shares)
            unit_price = decimal_value(trade.price)
            if not shares or not unit_price:
                return None
            gross = shares * unit_price
            purchase = trade.action == "buy"
            cash += settled_cash(gross, fee, purchase=purchase)
            if purchase:
                balance += shares
            else:
                balance -= shares
                if balance < 0:
                    return None
        else:
            return None
    if balance != closing:
        return None
    return float(round_money(closing * latest + cash - opening * previous))


def stock_day_profit(holding, code, quote, day, timestamp, evidence, trades):
    if (evidence is None or evidence.code != code or evidence.trade_date != day
            or timestamp is None or timestamp.date() != day
            or timestamp.strftime("%Y%m%d%H%M%S") < evidence.confirmed_quote_time
            or decimal_value(quote.get("prev_close")) != Decimal(evidence.previous_close)
            or trade_digest(trades) != evidence.trade_digest):
        return None
    return calculate_day(Decimal(evidence.opening_shares), holding.shares, quote.get("price"),
                         quote.get("prev_close"), trades, evidence.include_cash_dividends)
