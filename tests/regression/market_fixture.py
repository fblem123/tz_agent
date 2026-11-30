"""Deterministic suppliers for the independent market integration test."""
from datetime import datetime, timedelta, timezone
import os

from integrations.market import funds, stocks
from market_service.api import create_app

CHINA_TIME = timezone(timedelta(hours=8))


async def stock_fixture(codes):
    if os.getenv("MARKET_FIXTURE_FAIL"):
        return {}
    timestamp = datetime.now(CHINA_TIME).strftime("%Y%m%d%H%M%S")
    return {code: {"code": code, "name": "隔离行情", "price": 12 if code != "sh600000" else float("nan"),
                   "prev_close": 11, "quote_time": timestamp} for code in codes}


async def fund_fixture(codes):
    if os.getenv("MARKET_FIXTURE_FAIL"):
        return {}
    today = datetime.now(CHINA_TIME).date()
    return {code: {"code": code, "name": "隔离基金", "nav": 1.1, "est_nav": 1.1,
                   "nav_date": today.isoformat(),
                   "previous_nav_date": (today - timedelta(days=1)).isoformat(),
                   "previous_nav": 1.0} for code in codes}


async def stock_search(_keyword):
    return [{"code": "600036.SH", "name": "隔离行情"}]


async def fund_search(_keyword):
    return [{"code": "000001", "name": "隔离基金"}]


async def kline(_code, _days):
    return [{"date": "2025-01-03", "open": 11, "close": 12, "high": 12, "low": 11, "volume": 3}]


async def fund_history(_code, _limit):
    return [{"date": "2025-01-03", "nav": 1.1, "change_pct": 1}]


async def fund_flow(_code):
    return {"date": "2025-01-03", "net_inflow": "15"}


async def screen(**_params):
    return [{"code": "sh600036", "name": "隔离行情", "price": 12, "roe": 18, "pe": 6}]


stocks.fetch_stocks = stock_fixture
funds.fetch_funds = fund_fixture
stocks.search_stock = stock_search
stocks.get_stock_kline = kline
stocks.get_eastmoney_stocks = screen
funds.search_fund = fund_search
funds.fetch_fund_history = fund_history
funds.fetch_fund_flow = fund_flow
app = create_app(schedule=False)
