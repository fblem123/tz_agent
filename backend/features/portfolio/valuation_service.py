"""Load quotes and confirmed ledger evidence before calculating portfolio valuations."""
import asyncio
import re
from datetime import datetime, timezone

from features.portfolio import repository
from features.portfolio.fund_valuation import nav_pair
from features.portfolio.valuation import CHINA_TIME, quote_timestamp, value_holding
from shared.assets.codes import normalize_asset_code
from shared.assets.types import AssetType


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
            rows.append(value_holding(row, market, as_of, stock_evidence.get(row.id), stock_trades.get(code, ())))
        else:
            key = (row.id, keys.get(row.id))
            rows.append(value_holding(row, market, as_of, evidence.get(key), activity.get(key, ())))
    return as_of.isoformat(), rows
