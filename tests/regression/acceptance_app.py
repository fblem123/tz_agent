"""Real API running with deterministic market and email fixtures."""
from datetime import datetime
from pathlib import Path

from features.portfolio import service as portfolio
from features.portfolio.valuation import CHINA_TIME
from features.watchlist import service as watchlist
from features.workspace import accounts
from main import app  # noqa: F401


async def stocks(codes):
    return {code: {"code": code, "name": "验收银行", "price": 12.0, "prev_close": 11.0,
                   "quote_time": datetime.now(CHINA_TIME).strftime("%Y%m%d%H%M%S")}
            for code in codes if code == "sh600036"}


async def search(keyword, type):
    return [{"code": "sh600036", "name": "验收银行", "price": 12, "type": "stock"}]


def receive_mail(settings, address, code, *, reset=False):
    Path("/fixture", address + ".code").write_text(code)


portfolio.fetch_stocks = stocks
watchlist.search = search
accounts.send_verification_code = receive_mail
