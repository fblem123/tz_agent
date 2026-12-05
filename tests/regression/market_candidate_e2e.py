"""Run ledger valuation and reversal flows against the deployed internal-v1 API."""
import os
import tempfile
import inspect
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx

if "app" not in inspect.signature(httpx.Client.__init__).parameters:
    original_httpx_client_init = httpx.Client.__init__

    def compatible_httpx_client_init(self, *args, app=None, **kwargs):
        original_httpx_client_init(self, *args, **kwargs)

    httpx.Client.__init__ = compatible_httpx_client_init

from fastapi.testclient import TestClient

for key, value in {
    "DATABASE_URL": f"sqlite:///{Path(tempfile.mkdtemp()) / 'ledger.db'}",
    "WORKSPACE_ISOLATION": "false",
    "MARKET_SERVICE_URL": "http://127.0.0.1:8100",
    "MARKET_READ_MODE": "service",
    "MARKET_INTERNAL_TOKEN": "fixture",
    "MARKET_DATABASE_URL": "postgresql+psycopg://tzagent_market:qa-only@127.0.0.1/qa_market",
    "MARKET_DATABASE_SCHEMA": "acceptance_rc",
    "MARKET_REDIS_URL": "redis://127.0.0.1:6379/14",
    "MARKET_COORDINATION_REDIS_URL": "redis://127.0.0.1:6379/15",
    "CELERY_BROKER_URL": "redis://127.0.0.1:6379/13",
}.items():
    os.environ.setdefault(key, value)
os.environ["WORKSPACE_ISOLATION"] = "false"
os.environ["MARKET_READ_MODE"] = "service"

from main import app  # noqa: E402


today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
yesterday = today - timedelta(days=1)
two_days_ago = today - timedelta(days=2)


def request(client, method, path, *, expected=200, json=None, headers=None):
    response = client.request(method, path, json=json, headers=headers)
    assert response.status_code == expected, (method, path, response.status_code, response.text)
    return response.json() if response.content else None


with TestClient(app) as client:
    stock = request(client, "GET", "/api/market/stock/600036")
    assert stock["price_decimal"] == "12" and stock["quote_time"]
    quote = stock
    assert quote["source"] == "acceptance-fixture"
    holding = request(client, "POST", "/api/portfolio", json={
        "type": "stock", "code": "600036.SH", "shares": 10, "cost_price": 8,
        "buy_date": yesterday.isoformat(),
    })
    day = today.isoformat()
    trade = {"type": "stock", "code": "600036", "action": "buy", "date": day,
             "price": 11, "shares": 5, "sync_portfolio": True}
    applied = request(client, "POST", "/api/transactions", json=trade,
                      headers={"Idempotency-Key": "a10234b7-a6f5-45f1-90d4-6e50d343ef17"})
    request(client, "PUT", f"/api/portfolio/{holding['id']}/stock-day", json={
        "trade_date": day, "opening_shares": 10, "confirmed": True,
    })
    value = request(client, "GET", "/api/portfolio")
    stock_value, = [row for row in value["holdings"] if row["code"] == "sh600036"]
    assert stock_value["day_profit"] == 25, stock_value
    assert stock_value["market"]["record_id"] == quote["record_id"]

    funds = {}
    fund_sources = {}
    for code in ("000001", "000002"):
        funds[code] = request(client, "POST", "/api/portfolio", json={
            "type": "fund", "code": code, "holding_amount": 100, "yield_rate": 0,
        })
        nav = request(client, "GET", f"/api/market/fund/{code}")
        fund_sources[code] = nav["source"]
        period_end = today if code == "000001" else yesterday
        period_start = yesterday if code == "000001" else two_days_ago
        assert nav["nav_date"] == period_end.isoformat()
        request(client, "PUT", f"/api/portfolio/{funds[code]['id']}/fund-period", json={
            "basis": "closing_amount", "amount": 100, "confirmed": True,
            "nav_date": period_end.isoformat(), "previous_nav_date": period_start.isoformat(),
        })
    value = request(client, "GET", "/api/portfolio")
    by_code = {row["code"]: row for row in value["holdings"]}
    assert {code: by_code[code]["quote_source"] for code in funds} == fund_sources
    assert by_code["000001"]["day_profit"] == 9.09
    assert by_code["000002"]["day_profit"] == 9.09
    groups = value["summary"]["fund_daily_by_date"]
    assert [row["nav_date"] for row in groups] == [today.isoformat(), yesterday.isoformat()]
    assert [row["profit"] for row in groups] == [9.09, 9.09]

    reversal_path = f"/api/transactions/{applied['id']}/reversal"
    headers = {"Idempotency-Key": "b10234b7-a6f5-45f1-90d4-6e50d343ef17"}
    reversal = request(client, "POST", reversal_path, json={"reason": "验证行情切换前后账本一致"}, headers=headers)
    assert request(client, "POST", reversal_path, json={"reason": "验证行情切换前后账本一致"}, headers=headers) == reversal
    request(client, "GET", reversal_path)
    value = request(client, "GET", "/api/portfolio")
    stock_value, = [row for row in value["holdings"] if row["code"] == "sh600036"]
    assert (stock_value["shares"], stock_value["cost_price"], stock_value["total_profit"]) == (10, 8, 40)
    assert stock_value["day_profit"] is None

    old_url = os.environ["MARKET_SERVICE_URL"]
    with patch.dict(os.environ, {"MARKET_SERVICE_URL": "http://127.0.0.1:8199"}):
        missing = request(client, "GET", "/api/market/stock/600000")
        assert missing["quote_status"] == "unavailable", missing
        repeated = request(client, "POST", "/api/transactions", json=trade | {"code": "600100"},
                           headers={"Idempotency-Key": "c10234b7-a6f5-45f1-90d4-6e50d343ef17"})
        assert request(client, "POST", "/api/transactions", json=trade | {"code": "600100"},
                       headers={"Idempotency-Key": "c10234b7-a6f5-45f1-90d4-6e50d343ef17"})["id"] == repeated["id"]
        request(client, "POST", f"/api/transactions/{repeated['id']}/reversal",
                json={"reason": "行情服务中断期间验证交易回滚"},
                headers={"Idempotency-Key": "d10234b7-a6f5-45f1-90d4-6e50d343ef17"})
    os.environ["MARKET_SERVICE_URL"] = old_url

with TestClient(app) as refreshed_client:
    persisted = request(refreshed_client, "GET", "/api/portfolio")
    assert next(row for row in persisted["holdings"] if row["code"] == "sh600036")["shares"] == 10
    assert [row["nav_date"] for row in persisted["summary"]["fund_daily_by_date"]] == [today.isoformat(), yesterday.isoformat()]

print("PASS real internal-v1 adapter, precision, dated equity/NAV returns, reversal replay, refresh persistence and outage idempotency")
