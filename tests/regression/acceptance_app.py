"""Real API running with deterministic market and email fixtures."""
from datetime import datetime, timedelta
from pathlib import Path

from features.portfolio import service as portfolio
from features.portfolio.valuation import CHINA_TIME
from features.watchlist import service as watchlist
from features.workspace import accounts
from main import app  # noqa: F401


async def stocks(codes):
    names = {"sh600036": "验收银行", "sh600000": "历史仓位验收银行"}
    return {code: {"code": code, "name": names[code], "price": 12.0, "prev_close": 11.0,
                   "quote_time": datetime.now(CHINA_TIME).strftime("%Y%m%d%H%M%S")}
            for code in codes if code in names}


async def funds(codes):
    today = datetime.now(CHINA_TIME).date()
    dates = {"000001": today, "000002": today - timedelta(days=1)}
    return {code: {"nav_date": dates[code].isoformat(), "nav": 1.1, "previous_nav": 1.0,
                   "previous_nav_date": (dates[code] - timedelta(days=1)).isoformat(),
                   "est_change_pct": 10}
            for code in codes if code in dates}


async def search(keyword, type):
    return [{"code": "sh600036", "name": "验收银行", "price": 12, "type": "stock"}]


def receive_mail(settings, address, code, *, reset=False):
    Path("/fixture", address + ".code").write_text(code)


portfolio.fetch_stocks = stocks
portfolio.fetch_funds = funds
watchlist.search = search
accounts.send_verification_code = receive_mail
