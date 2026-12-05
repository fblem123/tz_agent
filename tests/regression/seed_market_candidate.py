"""Seed deterministic observations into the disposable shared PostgreSQL instance."""
import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from market_service import main as market

now = datetime.now(ZoneInfo("Asia/Shanghai"))
today = now.date()
yesterday = today - timedelta(days=1)
two_days_ago = today - timedelta(days=2)
market.metadata.create_all(market.engine)
record_ids = {}


def stock(code, name):
    previous_close = "11" if code == "sh600000" else "10"
    quote = market.standardize("stock", code, {
        "code": code, "name": name, "price": "12", "prev_close": previous_close, "currency": "CNY",
        "price_basis": "raw", "quote_time": now.isoformat(), "trading_date": today.isoformat(),
        "source": "acceptance-fixture",
    })
    asyncio.run(market.persist("stock", quote))
    record_ids[code] = read_record_id("stock", quote)


def fund(code, nav_date, previous_nav_date, nav, previous_nav):
    quote = market.standardize("fund", code, {
        "code": code, "nav": nav, "nav_date": nav_date.isoformat(),
        "previous_nav": previous_nav, "previous_nav_date": previous_nav_date.isoformat(),
        "data_type": "official_nav", "source": "acceptance-fixture",
    })
    asyncio.run(market.persist("fund", quote))
    record_ids[code] = read_record_id("fund", quote)


def read_record_id(asset_type, quote):
    from sqlalchemy import select

    data_type = "official_nav" if asset_type == "fund" else "realtime_quote"
    observation_date = quote.get("nav_date") or "latest"
    with market.engine.connect() as connection:
        payload = connection.scalar(select(market.market_records.c.payload).where(
            market.market_records.c.asset_type == asset_type,
            market.market_records.c.code == quote["code"],
            market.market_records.c.data_type == data_type,
            market.market_records.c.observation_date == observation_date,
        ))
    assert payload and payload.get("record_id"), payload
    return payload["record_id"]


stock("sh600036", "验收银行")
stock("sh600000", "历史仓位验收银行")
fund("000001", today, yesterday, "1.1", "1.0")
fund("000002", yesterday, two_days_ago, "1.1", "1.0")
Path("/fixture/market-seed.json").write_text(json.dumps(record_ids), encoding="utf-8")
print("PASS seeded two stock quotes and two dated official NAV pairs")
