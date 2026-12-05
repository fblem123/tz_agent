"""Collect existing supplier adapters and validate provider rows before persistence."""
import json
from datetime import datetime
from math import isfinite

from integrations.market import funds, stocks
from market_service.contract import Operation, Query
from shared.assets.codes import normalize_fund_code, normalize_stock_code


SOURCES = {
    Operation.STOCKS: "tencent.stock",
    Operation.INDICES: "tencent.stock",
    Operation.FUNDS: "tencent.fund+eastmoney.history",
    Operation.KLINE: "tencent.kline",
    Operation.STOCK_SEARCH: "eastmoney.stock_search",
    Operation.FUND_SEARCH: "eastmoney.fund_search",
    Operation.FUND_HISTORY: "eastmoney.fund_history",
    Operation.FUND_FLOW: "eastmoney.fund_flow",
    Operation.SCREEN: "eastmoney.screen",
}


def valid_date(value, formats=("%Y-%m-%d",)):
    if not isinstance(value, str):
        return False
    for fmt in formats:
        try:
            if datetime.strptime(value, fmt).strftime(fmt) == value:
                return True
        except ValueError:
            continue
    return False


def number(value, *, positive=False):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value) and (
        value > 0 if positive else value >= 0
    )


def clean_row(op, row):
    if not isinstance(row, dict):
        return None
    try:
        json.dumps(row, allow_nan=False)
    except (ValueError, TypeError, OverflowError):
        return None
    if op == Operation.KLINE:
        if not valid_date(row.get("date")) or not all(number(row.get(key), positive=True)
                                                     for key in ("open", "close", "low", "high")):
            return None
        if not number(row.get("volume")) or row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"]):
            return None
    elif op == Operation.FUND_HISTORY:
        if not valid_date(row.get("date")) or not number(row.get("nav"), positive=True):
            return None
    elif op == Operation.FUND_FLOW:
        if not valid_date(row.get("date"), ("%Y-%m-%d", "%Y%m%d")):
            return None
    else:
        normalize = normalize_fund_code if op in {Operation.FUNDS, Operation.FUND_SEARCH} else normalize_stock_code
        code = row.get("code")
        if not isinstance(code, str) or not (normalized := normalize(code)):
            return None
        row = {**row, "code": normalized}
        if op in {Operation.STOCKS, Operation.INDICES, Operation.SCREEN} and not number(row.get("price"), positive=True):
            return None
        if op == Operation.STOCKS and not valid_date(row.get("quote_time"), ("%Y%m%d%H%M%S", "%Y-%m-%d")):
            return None
        if op == Operation.FUNDS:
            if not valid_date(row.get("nav_date")) or not number(row.get("nav"), positive=True):
                return None
            # An invalid comparison point must not be presented as a confirmed NAV pair.
            previous = row.get("previous_nav_date")
            if not valid_date(previous) or previous >= row["nav_date"] or not number(row.get("previous_nav"), positive=True):
                row.update(previous_nav_date=None, previous_nav=None)
    return row


async def collect(query: Query):
    op, keys = query.operation, query.keys
    if op in {Operation.STOCKS, Operation.FUNDS}:
        fetch = stocks.fetch_stocks if op == Operation.STOCKS else funds.fetch_funds
        raw = await fetch(keys)
        return {key: row for key in keys if (row := clean_row(op, raw.get(key))) and row["code"] == key}
    if op == Operation.INDICES:
        raw = await stocks.fetch_market_indices()
    elif op == Operation.STOCK_SEARCH:
        raw = await stocks.search_stock(keys[0])
    elif op == Operation.FUND_SEARCH:
        raw = await funds.search_fund(keys[0])
    elif op == Operation.KLINE:
        raw = await stocks.get_stock_kline(keys[0], query.limit or 65)
    elif op == Operation.FUND_HISTORY:
        raw = await funds.fetch_fund_history(keys[0], query.limit or 20)
    elif op == Operation.FUND_FLOW:
        row = clean_row(op, await funds.fetch_fund_flow(keys[0]))
        return {"result": row} if row else {}
    else:
        raw = await stocks.get_eastmoney_stocks(page=query.page or 1, page_size=query.limit or 200)
    rows = [row for item in raw if (row := clean_row(op, item))]
    if op in {Operation.STOCK_SEARCH, Operation.FUND_SEARCH}:
        # 搜索词只传给供应商，不写入持久化快照。
        return {"result": rows}
    return {"result": rows} if rows else {}
