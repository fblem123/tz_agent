"""The existing FastAPI app consumes real internal HTTP, with an isolated ledger."""
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as temp:
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(temp) / 'ledger.db'}"
    os.environ["WORKSPACE_ISOLATION"] = "false"
    os.environ["RAG_EMBEDDING_DIR"] = ""
    from main import app

    with TestClient(app) as client:
        stock = client.get("/api/market/stock/600036").json()
        assert stock["code"] == "sh600036" and stock["price"] == 12, stock
        assert "fetched_at" not in stock
        assert client.get("/api/market/stock/600000").status_code == 404
        fund = client.get("/api/market/fund/000001").json()
        assert fund["nav"] == 1.1 and fund["previous_nav"] == 1, fund
        assert len(client.get("/api/market/indices").json()) == 4
        for kind, code in (("stock", "sh600036"), ("fund", "000001")):
            found = client.get("/api/watchlist/search", params={"keyword": "隔离", "type": kind}).json()
            assert found[0]["code"] == code, found
        analysis = client.get("/api/watchlist/stock/600036/analysis").json()
        assert analysis["kline"] and analysis["kline"][0]["close"] == 12, analysis
        analysis = client.get("/api/watchlist/fund/000001/analysis").json()
        assert analysis["history"][0]["nav"] == 1.1 and analysis["flow"]["net_inflow"] == "15", analysis
        screened = client.get("/api/strategy/screen", params={"roe_min": 10}).json()
        assert screened["source"] == "eastmoney" and screened["stocks"][0]["code"] == "sh600036", screened
        entry = client.post("/api/portfolio", json={
            "type": "stock", "code": "600036", "shares": 10, "cost_price": 10,
        })
        assert entry.status_code == 200, entry.text
        value = client.get("/api/portfolio").json()
        assert value["summary"]["total_assets"] == 120, value
        assert value["summary"]["total_profit"] == 20, value
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        confirmed = client.put(f"/api/portfolio/{entry.json()['id']}/stock-day", json={
            "trade_date": today, "opening_shares": 10, "confirmed": True,
        })
        assert confirmed.status_code == 200, confirmed.text
        assert client.get("/api/portfolio").json()["summary"]["today_profit"] == 10
        assert client.get("/api/transactions").json() == []
print("PASS original market and portfolio endpoints, external valuation and stock day calculation")
