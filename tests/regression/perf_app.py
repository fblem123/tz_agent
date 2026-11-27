"""Ordinary API load fixture with in-memory quotes and real workspace storage."""
import hashlib
from datetime import datetime

from sqlalchemy import insert

from database import init_db, initialize_workspace, workspace_id, workspace_session
from features.portfolio import service as portfolio
from features.portfolio.valuation import CHINA_TIME
from features.watchlist import service as watchlist
from main import app  # noqa: F401
from models import Holding, Transaction, WatchItem

ACCOUNTS = 5
HOLDINGS = 30
WATCHLIST = 50
TRANSACTIONS = 250
CODES = [f"sh{600000 + index}" for index in range(WATCHLIST)]


async def quotes(codes):
    timestamp = datetime.now(CHINA_TIME).strftime("%Y%m%d%H%M%S")
    return {code: {"code": code, "price": 12.5, "prev_close": 12, "quote_time": timestamp}
            for code in codes}


portfolio.fetch_stocks = quotes
watchlist.fetch_stocks = quotes


def seed():
    init_db()
    today = datetime.now(CHINA_TIME).date()
    for index in range(ACCOUNTS):
        identity = hashlib.sha256(f"fixture-{index}".encode()).hexdigest()
        initialize_workspace(identity)
        token = workspace_id.set(identity)
        try:
            with workspace_session() as db, db.begin():
                db.execute(insert(Holding), [{"type": "stock", "code": code, "shares": 100, "cost_price": 10}
                                             for code in CODES[:HOLDINGS]])
                db.execute(insert(WatchItem), [{"type": "stock", "code": code} for code in CODES])
                db.execute(insert(Transaction), [
                    {"type": "stock", "code": CODES[row % HOLDINGS], "date": today, "action": "buy",
                     "shares": 100, "price": 10, "amount": 1000, "fee": 0, "sync_portfolio": 0}
                    for row in range(TRANSACTIONS)
                ])
        finally:
            workspace_id.reset(token)


if __name__ == "__main__":
    seed()
