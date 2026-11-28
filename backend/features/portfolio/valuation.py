"""Single valuation policy for the portfolio, assistant and reports."""
import asyncio
import math
import re
from datetime import datetime, timedelta, timezone

from features.portfolio import repository
from features.portfolio.fund_valuation import daily_profit, nav_pair
from features.portfolio.stock_valuation import decimal_value, stock_day_profit
from shared.assets.types import AssetType
from shared.assets.codes import normalize_asset_code

QUOTE_MAX_AGE = timedelta(hours=96)
CHINA_TIME = timezone(timedelta(hours=8))
QUOTE_FIELDS = {AssetType.STOCK: ("price", "quote_time", "腾讯股票行情"),
                AssetType.FUND: ("nav", "nav_date", "腾讯基金净值")}


def _number(value, minimum=0):
    if isinstance(value, (float, int)) and math.isfinite(value) and (minimum is None or value >= minimum):
        return value
    return None


def quote_timestamp(value):
    for fmt in ("%Y%m%d%H%M%S", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=CHINA_TIME)
        except (TypeError, ValueError):
            continue
    return None


def _rounded(value):
    return round(value, 2) if _number(value, minimum=None) is not None else None


def _value_stock(holding, quote, _as_of):
    shares, cost_price = _number(holding.shares), _number(holding.cost_price)
    cost = shares * cost_price if shares is not None and cost_price is not None else None
    price = quote.get("price")
    if shares is None or price is None:
        return None, cost, None, None, None
    value = shares * price
    profit = value - cost if cost is not None else None
    rate = profit / cost * 100 if cost else None
    return value, cost, None, profit, rate


def _value_fund(holding, quote, _as_of):
    amount, rate = _number(holding.holding_amount), _number(holding.yield_rate, minimum=None)
    factor = 1 + rate / 100 if rate is not None else None
    cost = amount / factor if amount is not None and factor and factor > 0 else None
    if amount is None or not quote:
        return None, cost, None, None, None
    profit = amount - cost if cost is not None else None
    return amount, cost, None, profit, rate if cost is not None else None


HANDLERS = {AssetType.STOCK: _value_stock, AssetType.FUND: _value_fund}


def _row(holding, market, as_of, evidence=None, actions=()):
    kind = holding.type
    code = normalize_asset_code(kind, holding.code)
    quote = market.get(kind, {}).get(code) or {}
    quote = {key: None if isinstance(value, float) and not math.isfinite(value) else value
             for key, value in quote.items()}
    timestamp = None
    period = None
    stock_date = None
    missing = []
    quote_status = "missing"
    value = cost = day_profit = profit = rate = None
    if kind in HANDLERS:
        price_field, time_field, source = QUOTE_FIELDS[kind]
        if not _number(quote.get(price_field)):
            missing.append(price_field)
        timestamp = quote_timestamp(quote.get(time_field))
        if timestamp is None or timestamp > as_of:
            timestamp = None
            missing.append("quote_time")
        freshness = timestamp
        if freshness is not None and kind == AssetType.FUND:
            freshness += timedelta(days=1)
        if not missing:
            quote_status = "stale" if as_of - freshness > QUOTE_MAX_AGE else "available"
        value, cost, day_profit, profit, rate = HANDLERS[kind](
            holding, quote if quote_status == "available" else {}, as_of,
        )
        if kind == AssetType.FUND:
            if timestamp:
                timestamp = timestamp.date()
            period = nav_pair(quote)
            if quote_status == "available":
                day_profit = daily_profit(evidence, quote, actions) if evidence is None or evidence.code == code else None
            if day_profit is None:
                missing.append("fund_period_evidence")
        elif quote_status == "available":
            day = as_of.astimezone(CHINA_TIME).date()
            if timestamp.date() == day and decimal_value(quote.get("prev_close")):
                stock_date = day.isoformat()
            day_profit = stock_day_profit(holding, code, quote, day, timestamp, evidence, actions)
            if day_profit is None:
                missing.append("stock_day_evidence")
    else:
        source = None
        missing.append("asset_type")
    value = _rounded(value)
    if value is None:
        missing.append("value")
        profit = rate = None
        if kind != AssetType.FUND:
            day_profit = None
    return {
        "id": holding.id, "type": kind, "code": code, "name": holding.name or quote.get("name") or code,
        "holding_amount": _number(holding.holding_amount, None), "yield_rate": _number(holding.yield_rate, None),
        "shares": _number(holding.shares, None), "cost_price": _number(holding.cost_price, None),
        "buy_date": holding.buy_date.isoformat() if holding.buy_date else None,
        "market": quote, "current_value": value, "cost_amount": _rounded(cost),
        "stock_day_date": stock_date,
        "fund_amount_basis": "registered_snapshot" if kind == AssetType.FUND else None,
        "fund_nav_date": timestamp.isoformat() if kind == AssetType.FUND and timestamp else None,
        "fund_previous_nav_date": period[1].isoformat() if period else None,
        "day_profit": _rounded(day_profit), "total_profit": _rounded(profit), "profit_rate": _rounded(rate),
        "valuation_status": "available" if value is not None else "unsupported_type" if source is None else "missing",
        "quote_status": quote_status, "quote_source": source if quote else None,
        "quote_time": timestamp.isoformat() if timestamp else None, "missing_fields": missing,
    }


async def load_valuations(holdings, fetch_stocks, fetch_funds):
    async def fetch(kind, provider):
        pattern = r"(sh|sz|bj)[0-9]{6}" if kind == AssetType.STOCK else r"[0-9]{6}"
        codes = list(dict.fromkeys(
            code for row in holdings if row.type == kind
            if re.fullmatch(pattern, code := normalize_asset_code(kind, row.code))
        ))
        return await provider(codes) if codes else {}

    stocks, funds = await asyncio.gather(fetch(AssetType.STOCK, fetch_stocks), fetch(AssetType.FUND, fetch_funds))
    as_of = datetime.now(timezone.utc)
    market = {AssetType.STOCK: stocks, AssetType.FUND: funds}
    keys = {}
    for row in holdings:
        if row.type == AssetType.FUND and (pair := nav_pair(funds.get(normalize_asset_code(row.type, row.code), {}))):
            keys[row.id] = pair[0]
    evidence = await repository.fund_periods(list(keys.items()))
    activity = await repository.fund_period_activity(evidence)
    trade_date = as_of.astimezone(CHINA_TIME).date()
    stock_ids = [
        row.id for row in holdings
        if row.type == AssetType.STOCK
        and (stamp := quote_timestamp(stocks.get(normalize_asset_code(row.type, row.code), {}).get("quote_time")))
        and stamp.date() == trade_date
    ]
    stock_evidence = await repository.stock_days(stock_ids, trade_date)
    stock_trades = await repository.stock_day_activity(stock_evidence, trade_date)
    rows = []
    for row in holdings:
        if row.type == AssetType.STOCK:
            code = normalize_asset_code(row.type, row.code)
            rows.append(_row(row, market, as_of, stock_evidence.get(row.id), stock_trades.get(code, ())))
        else:
            key = (row.id, keys.get(row.id))
            rows.append(_row(row, market, as_of, evidence.get(key), activity.get(key, ())))
    return as_of.isoformat(), rows


def summarize_valuations(rows):
    def total(items, field):
        known = [item[field] for item in items if item[field] is not None]
        return _rounded(sum(known)) if known or not items else None

    total_assets = total(rows, "current_value")
    for row in rows:
        value = row["current_value"]
        row["weight_pct"] = _rounded(value / total_assets * 100) if value is not None and total_assets else None

    missing = sum(row["current_value"] is None for row in rows)
    stock_rows = [row for row in rows if row.get("type") == AssetType.STOCK]
    fund_rows = [row for row in rows if row.get("type") == AssetType.FUND]
    by_date = {}
    for row in fund_rows:
        quote_date = row.get("quote_time")
        if quote_date:
            by_date.setdefault(quote_date, []).append(row)
    fund_periods = []
    for date, items in sorted(by_date.items(), reverse=True):
        known = sum(row["day_profit"] is not None for row in items)
        count = len(fund_rows) - known
        fund_periods.append({"nav_date": date, "profit": total(items, "day_profit"),
                             "missing_count": count, "incomplete": count > 0})

    summary = {
        "total_assets": total_assets, "total_cost": total(rows, "cost_amount"),
        "total_profit": total(rows, "total_profit"), "today_profit": total(stock_rows, "day_profit") if stock_rows or not rows else None,
        "unvalued_count": missing, "valued_count": len(rows) - missing,
        "unvalued_today_count": sum(row["day_profit"] is None for row in stock_rows),
        "fund_daily_by_date": fund_periods,
        "fund_daily_missing_count": sum(row["day_profit"] is None for row in fund_rows),
        "unvalued_profit_count": sum(row["total_profit"] is None for row in rows),
        "valuation_status": "missing" if rows and missing == len(rows) else "partial" if missing else "complete",
    }
    comparable = [row for row in rows if row["total_profit"] is not None and row["cost_amount"] is not None]
    basis = total(comparable, "cost_amount")
    profit = total(comparable, "total_profit")
    summary["total_profit_rate"] = _rounded(profit / basis * 100) if basis and profit is not None else None
    for kind in AssetType:
        items = [row for row in rows if row["type"] == kind]
        for suffix, field in (("total", "total_profit"), ("assets", "current_value")):
            summary[f"{kind}_{suffix}"] = total(items, field)
    summary["stock_today"] = summary["today_profit"]
    summary["fund_today"] = None if fund_rows else 0
    return summary
