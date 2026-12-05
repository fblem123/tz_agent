"""Deterministic position and realized-return calculations for trade application and replay."""
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext

from features.transactions.rules import TradeAction, TransactionCreate
from shared.errors import ApplicationError
from shared.settlement import MONEY_UNIT

SHARE_UNIT = Decimal("0.0001")


@dataclass
class Position:
    name: str | None = None
    holding_amount: float | None = None
    yield_rate: float | None = None
    shares: float | None = None
    cost_price: float | None = None
    buy_date: date | None = None


def _rounded(value, unit, rounding=ROUND_HALF_UP):
    with localcontext() as context:
        context.prec = max(28, value.adjusted() + 8)
        return value.quantize(unit, rounding=rounding)


def _number(value):
    return Decimal(str(value if value is not None else 0))


def sell_quantity(body: TransactionCreate):
    if body.type == "fund":
        quantity, unit = _number(body.amount), MONEY_UNIT
    else:
        quantity, unit = _number(body.shares), SHARE_UNIT

    label = "卖出金额" if body.type == "fund" else "卖出股数"
    if quantity <= 0:
        raise ApplicationError(422, f"{label}必须大于 0。")
    if quantity != _rounded(quantity, unit):
        raise ApplicationError(422, f"{label}最多保留 {abs(unit.as_tuple().exponent)} 位小数。")
    try:
        finite = Decimal(str(float(quantity))).is_finite()
    except OverflowError:
        finite = False
    if not finite:
        raise ApplicationError(422, f"{label}超出可记录范围。")
    return quantity


def _display(quantity):
    rendered = format(quantity, "f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def remaining_after_sell(body: TransactionCreate, holding: Position | None, quantity: Decimal) -> float:
    unit = MONEY_UNIT if body.type == "fund" else SHARE_UNIT
    label = " 元" if body.type == "fund" else " 股"
    raw = None if not holding else holding.holding_amount if body.type == "fund" else holding.shares
    available = _number(raw)
    if not available.is_finite() or available < 0:
        raise ApplicationError(409, "该标的持仓数量异常，请核对后再卖出。")
    if quantity > available:
        available = _rounded(available, unit, ROUND_DOWN)
        raise ApplicationError(409, f"当前可卖 {_display(available)}{label}，申请卖出 {_display(quantity)}{label}。")
    return float(available - quantity)


def apply_trade(body: TransactionCreate, opening: Position | None) -> tuple[Position, Decimal]:
    """Apply one validated trade to a copy of the opening position."""
    holding = replace(opening) if opening is not None else None
    if body.action == TradeAction.SELL:
        quantity = sell_quantity(body)
        remaining = remaining_after_sell(body, holding, quantity)
        fee = _number(body.fee)
        if body.type == "fund":
            rate = Decimal(1) + _number(holding.yield_rate) / 100
            cost = quantity / rate if rate > Decimal("0.0001") else quantity
            realized = _rounded(quantity - fee - cost, MONEY_UNIT)
            holding.holding_amount = remaining
            if remaining == 0:
                holding.yield_rate = 0.0
        else:
            realized = _rounded(quantity * (_number(body.price) - _number(holding.cost_price)) - fee, MONEY_UNIT)
            holding.shares = remaining
        return holding, realized

    if holding is None:
        if body.action == TradeAction.DIVIDEND:
            raise ApplicationError(409, "该标的没有持仓，无法同步分红。")
        holding = Position()
    fee = float(body.fee or 0.0)
    amt = float(body.amount or 0.0)

    if body.type == "fund":
        old_amt = float(holding.holding_amount or 0.0)
        old_rate = float(holding.yield_rate or 0.0)
        denom = 1.0 + old_rate / 100.0
        old_cost = old_amt / denom if denom > 1e-4 else old_amt
        if body.action == TradeAction.BUY:
            net_add = max(0.0, amt - fee)
            new_amt = round(old_amt + net_add, 2)
            new_cost = old_cost + amt
            holding.holding_amount = new_amt
            holding.yield_rate = round((new_amt - new_cost) / new_cost * 100.0, 2) if new_cost > 0 else 0.0
            if body.name:
                holding.name = body.name
        elif body.action == TradeAction.DIVIDEND and holding:
            # 现金分红摊薄持仓成本，提高持有收益率展示准确性
            new_cost = max(0.01, old_cost - max(0.0, amt - fee))
            holding.yield_rate = round((old_amt - new_cost) / new_cost * 100.0, 2) if old_amt > 0 else 0.0

    elif body.type == "stock":
        price = float(body.price or 0.0)
        shares = float(body.shares or 0.0)
        if body.action == TradeAction.BUY:
            if not Decimal(str(shares)).is_finite() or round(shares, 4) <= 0:
                raise ApplicationError(422, "买入股数必须大于 0。")
            old_shares = float(holding.shares or 0.0)
            old_cost = float(holding.cost_price or 0.0)
            new_shares = old_shares + shares
            total_spend = shares * price + fee if price > 0 else amt + fee
            new_cost = (old_shares * old_cost + total_spend) / new_shares if new_shares > 0 else price
            holding.shares = round(new_shares, 4)
            holding.cost_price = round(new_cost, 4)
            if old_shares <= 0 or not holding.buy_date:
                holding.buy_date = body.date
            if body.name:
                holding.name = body.name
        elif body.action == TradeAction.DIVIDEND and holding:
            cur_shares = float(holding.shares or 0.0)
            if cur_shares > 0:
                per_share_div = max(0.0, amt - fee) / cur_shares
                holding.cost_price = round(max(0.0, float(holding.cost_price or 0.0) - per_share_div), 4)

    return holding, Decimal(0)


def replay_conflict(trade_id: int, trade_date: date, detail: str) -> ApplicationError:
    return ApplicationError(409, f"撤销后流水 #{trade_id}（{trade_date}）无法重放：{detail}",
                            code="TRADE_REPLAY_CONFLICT")


def replay_trades(opening: Position | None, opening_profit: Decimal,
                  trades: Iterable[tuple[int, TransactionCreate]]
                  ) -> tuple[Position | None, Decimal, list[dict]]:
    """Replay entries in their supplied application order, which the caller obtains under lock."""
    position, realized = opening, opening_profit
    audit = []
    for trade_id, trade in trades:
        try:
            position, profit = apply_trade(trade, position)
        except ApplicationError as error:
            raise replay_conflict(trade_id, trade.date, error.detail) from error
        realized += profit
        audit.append({"transaction_id": trade_id, "realized_profit": str(profit)})
    return position, realized, audit
