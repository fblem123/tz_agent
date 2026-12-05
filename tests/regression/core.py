"""Core API and market computations with deterministic provider fixtures."""
import asyncio
import csv
import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from threading import Barrier
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

DB = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_URL=os.environ.get("CORE_REGRESSION_DATABASE_URL") or f"sqlite:///{DB.name}/core.db")
from database import SessionLocal, engine, init_db  # noqa: E402
from main import app  # noqa: E402
from features.transactions.service import ACCOUNT_ID, _market_today, _sync_to_portfolio  # noqa: E402
from models import FundPeriod, Holding, StockDay, StrategyPreset, TradeLedgerEvent, Transaction, TransactionRequest, WatchItem  # noqa: E402
from shared.assets.codes import normalize_fund_code, normalize_stock_code  # noqa: E402
from features.portfolio.valuation import CHINA_TIME, summarize_valuations  # noqa: E402
from features.market.analysis import analyze_fund, analyze_stock  # noqa: E402
from integrations.market.stocks import _parse_one  # noqa: E402

STOCK = {"quote_time": datetime.now(CHINA_TIME).strftime("%Y%m%d%H%M%S"), "code": "sh600036", "name": "测试银行", "price": 12.0, "prev_close": 11.0,
         "change_pct": 9.09, "pe": 10, "pb": 1, "turnover": 2, "market_cap": 300, "roe": 15}
FUND = {"nav_date": datetime.now(CHINA_TIME).date().isoformat(), "code": "000001", "name": "测试基金", "nav": 1.1, "est_change_pct": 2}


class Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("CORE_REGRESSION_DATABASE_URL") and inspect(engine).get_table_names():
            raise RuntimeError("CORE_REGRESSION_DATABASE_URL must point to an empty disposable database")
        cls.resources = ExitStack()
        cls.client = cls.resources.enter_context(TestClient(app))
        for route in ("portfolio", "watchlist"):
            cls.resources.enter_context(patch(f"features.{route}.service.fetch_stocks", AsyncMock(
                side_effect=lambda codes: {code: STOCK for code in codes if code == STOCK["code"]})))
            cls.resources.enter_context(patch(f"features.{route}.service.fetch_funds", AsyncMock(
                side_effect=lambda codes: {code: FUND for code in codes if code == FUND["code"]})))
        cls.addClassCleanup(cls.resources.close)

    def setUp(self):
        with SessionLocal() as db:
            for table in (TradeLedgerEvent, TransactionRequest, FundPeriod, StockDay, Holding, WatchItem, StrategyPreset, Transaction):
                db.query(table).delete()
            db.commit()

    def request(self, method, url, **kwargs):
        if method in ("POST", "PUT") and url.startswith("/api/transactions") and "headers" not in kwargs:
            kwargs["headers"] = {"Idempotency-Key": str(uuid4())}
        return self.client.request(method, url, **kwargs)

    def call(self, method, url, status=200, **kwargs):
        response = self.request(method, url, **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def holding(self, code):
        rows = self.call("GET", "/api/portfolio")["holdings"]
        return next(row for row in rows if row["code"] == code)

    def test_readiness_fails_without_database_but_process_remains_live(self):
        self.assertEqual(self.call("GET", "/ready"), {"status": "ready", "database": "ok"})
        with patch("main.check_database", return_value=False):
            self.assertEqual(self.call("GET", "/ready", 503),
                             {"status": "not_ready", "database": "unavailable"})
            self.assertEqual(self.call("GET", "/health"), {"status": "ok"})

    def test_core01_health_openapi_and_normalization(self):
        self.assertEqual(self.call("GET", "/health"), {"status": "ok"})
        paths = self.call("GET", "/openapi.json")["paths"]
        self.assertIn("/api/portfolio", paths)
        self.assertIn("/api/assistant/query", paths)
        for path in ("/api/assistant/research/documents", "/api/assistant/reports"):
            self.call("GET", path, 404)
        for raw, norm in [("600036.SH", "sh600036"), ("000001", "sz000001"), ("920001", "bj920001")]:
            self.assertEqual(normalize_stock_code(raw), norm)
        self.assertEqual(normalize_fund_code("000001.of"), "000001")

    def test_workspace_login_issues_a_signed_cookie_only_for_the_gateway(self):
        key = "fixture-workspace-signing-key-" * 2
        login = "/internal/workspace-login"
        auth = "/internal/workspace-auth"
        with patch.dict(os.environ, {"WORKSPACE_SESSION_SECRET": key}):
            self.call("GET", login, 403)
            self.call("GET", auth, 403)
            response = self.request("GET", login, follow_redirects=False,
                                    headers={"X-Tzagent-Login-Secret": key})
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["Location"], "/portfolio")
            self.assertIn("HttpOnly", response.headers["Set-Cookie"])
            self.assertIn("Secure", response.headers["Set-Cookie"])
            cookie = response.cookies["tz_workspace_session"]
            for value, expected in ((cookie, 204), (cookie + "x", 403)):
                self.assertEqual(self.request("GET", auth, headers={"Cookie": f"tz_workspace_session={value}"}).status_code, expected)
        self.client.cookies.clear()

    def test_core02_market_endpoints_and_missing(self):
        with patch("features.market.api.fetch_stock", AsyncMock(return_value=STOCK)) as stock, \
             patch("features.market.api.fetch_fund", AsyncMock(return_value=FUND)) as fund, \
             patch("features.market.api.fetch_market_indices", AsyncMock(return_value=[STOCK])):
            self.assertEqual(self.call("GET", "/api/market/indices")[0]["price"], 12)
            self.assertEqual(self.call("GET", "/api/market/stock/600036.SH"), STOCK)
            stock.assert_awaited_once_with("sh600036")
            self.assertEqual(self.call("GET", "/api/market/fund/000001.OF"), FUND)
            fund.assert_awaited_once_with("000001")
            stock.return_value = fund.return_value = None
            self.call("GET", "/api/market/stock/600036", 404)
            self.call("GET", "/api/market/fund/000001", 404)

    def test_core03_market_payload_timestamp_and_bad_payload(self):
        parts = [""] * 50
        for index, value in {1: "测试银行", 3: "12", 4: "11", 30: "20250102150000", 33: "13", 34: "10"}.items():
            parts[index] = value
        quote = _parse_one("sh600036", "~".join(parts))
        self.assertEqual(quote["quote_time"], "20250102150000")
        self.assertEqual(quote["change"], 1)
        self.assertIsNone(_parse_one("sh600036", "bad"))

    def test_core04_holdings_crud_valuation_and_duplicates(self):
        stock = {"type": "stock", "code": "600036.SH", "shares": 100, "cost_price": 10}
        item = self.call("POST", "/api/portfolio", json=stock)
        self.call("POST", "/api/portfolio", 400, json={**stock, "code": "sh600036"})
        self.call("POST", "/api/portfolio", 400, json={**stock, "code": " "})
        self.call("POST", "/api/portfolio", json={"type": "fund", "code": "000001", "holding_amount": 800, "yield_rate": 0})
        snapshot = self.call("GET", "/api/portfolio")
        self.assertEqual(snapshot["summary"]["total_assets"], 2000)
        self.assertEqual(snapshot["summary"]["total_profit"], 200)
        self.assertEqual(self.holding("sh600036")["weight_pct"], 60)
        self.assertIsNone(self.holding("000001")["day_profit"])
        self.call("PUT", f"/api/portfolio/{item['id']}", json={"shares": 50})
        self.assertEqual(self.holding("sh600036")["current_value"], 600)
        self.call("DELETE", f"/api/portfolio/{item['id']}")
        self.call("DELETE", f"/api/portfolio/{item['id']}", 404)
        self.call("PUT", f"/api/portfolio/{item['id']}", 404, json={"shares": 1})

    def test_core05_csv_utf8_gbk_update_and_export(self):
        content = "type,code,name,holding_amount,yield_rate,shares,cost_price,buy_date\nfund,000001,测试基金,125,0,,,,\nstock,600036,银行,,,5,10,2025/01/02\n"
        for encoding, expected in (("utf-8-sig", {"imported": 2, "updated": 0}), ("gb18030", {"imported": 0, "updated": 2})):
            self.assertEqual(self.call("POST", "/api/portfolio/import",
                files={"file": ("holdings.csv", content.encode(encoding), "text/csv")}), expected)
        raw = self.client.get("/api/portfolio/export/csv")
        self.assertEqual(raw.status_code, 200)
        self.assertTrue(raw.content.startswith(b"\xef\xbb\xbf"))
        exported = {row["code"]: row for row in csv.DictReader(io.StringIO(raw.content.decode("utf-8-sig")))}
        self.assertEqual(exported["000001"]["name"], "测试基金")
        self.assertEqual(exported["sh600036"]["buy_date"], "2025-01-02")

    def test_csv_rejects_bad_values_and_rolls_back_earlier_rows(self):
        header = "type,code,shares,cost_price,buy_date\n"
        valid = "stock,600036,5,10,2025-01-02\n"
        for invalid in ("stock,000001,NaN,1,\n", "stock,000001,2,inf,\n",
                        "stock,000001,abc,1,\n", "stock,000001,2,1,2025-02-30\n",
                        'stock,000001,"2,1,\n'):
            with self.subTest(invalid=invalid):
                result = self.call("POST", "/api/portfolio/import", 422,
                                   files={"file": ("holdings.csv", header + valid + invalid, "text/csv")})
                self.assertIn("第 3 行", result["detail"])
                self.assertEqual(self.call("GET", "/api/portfolio")["holdings"], [])
        self.call("POST", "/api/portfolio/import", 422,
                  files={"file": ("holdings.csv", "name,shares\n", "text/csv")})

    def test_valuation_releases_db_connections_before_market_io(self):
        self.call("POST", "/api/portfolio", json={"type": "stock", "code": "600036", "shares": 5})
        self.call("POST", "/api/watchlist", json={"type": "stock", "code": "600036"})

        async def quote(_codes):
            self.assertEqual(engine.pool.checkedout(), 0)
            return {STOCK["code"]: STOCK}

        for route in ("portfolio", "watchlist"):
            with patch(f"features.{route}.service.fetch_stocks", side_effect=quote):
                self.call("GET", f"/api/{route}")

    def test_valuation_handles_aggregate_overflow_with_known_cost(self):
        row = {"type": "stock", "current_value": 1e308, "cost_amount": 100,
               "day_profit": None, "total_profit": 1e308}
        summary = summarize_valuations([dict(row), dict(row)])
        self.assertEqual(summary["total_cost"], 200)
        self.assertIsNone(summary["total_profit"])
        self.assertIsNone(summary["total_profit_rate"])

    def test_strategy_rejects_non_finite_filters_before_fetching_quotes(self):
        with patch("features.strategy.service._load_universe", AsyncMock(return_value=([STOCK], "eastmoney"))) as quotes:
            self.call("GET", "/api/strategy/screen?pe_max=NaN", 422)
            quotes.assert_not_awaited()

    def test_market_rejects_non_finite_provider_quote(self):
        parts = [""] * 50
        parts[3], parts[4] = "Infinity", "10"
        self.assertIsNone(_parse_one("sh600036", "~".join(parts)))

    def test_core06_demo_idempotence_and_missing_quote(self):
        self.assertEqual(self.call("POST", "/api/portfolio/demo")["added"], 6)
        self.assertEqual(self.call("POST", "/api/portfolio/demo")["added"], 0)
        row = self.holding("sz300750")
        self.assertIsNone(row["current_value"])
        self.assertGreater(row["cost_amount"], 0)
        self.assertEqual(row["valuation_status"], "missing")

    def test_core07_transactions_stock_buy_sell_dividend_and_sync(self):
        base = {"type": "stock", "code": "600036", "name": "测试银行", "action": "buy",
                "date": _market_today().isoformat(), "price": 10, "shares": 100, "amount": 1000, "fee": 10}
        tx = self.call("POST", "/api/transactions", json=base)
        self.assertFalse(tx["sync_portfolio"])
        self.call("POST", f"/api/transactions/{tx['id']}/sync")
        self.call("POST", f"/api/transactions/{tx['id']}/sync", 400)
        self.assertEqual(self.holding("sh600036")["cost_price"], 10.1)
        self.call("POST", "/api/transactions", json={**base, "price": 20, "sync_portfolio": True})
        self.assertEqual(self.holding("sh600036")["cost_price"], 15.1)
        self.call("POST", "/api/transactions", json={**base, "action": "sell", "shares": 50, "sync_portfolio": True})
        self.assertEqual(self.holding("sh600036")["shares"], 150)
        self.call("POST", "/api/transactions", json={**base, "action": "dividend", "amount": 160, "sync_portfolio": True})
        self.assertEqual(self.holding("sh600036")["cost_price"], 14.1)
        rejected = self.call("DELETE", f"/api/transactions/{tx['id']}", 409)
        self.assertEqual(rejected["code"], "SYNCED_TRANSACTION_IMMUTABLE")
        self.assertEqual(len(self.call("GET", "/api/transactions")), 4)
        self.assertEqual(self.holding("sh600036")["shares"], 150)

    def test_core08_transactions_fund_and_filters(self):
        today = _market_today().isoformat()
        base = {"type": "fund", "code": "000001", "name": "测试基金", "date": today,
                "fee": 10, "sync_portfolio": True}
        for action, amount, value in [("buy", 100, 90), ("buy", 50, 130), ("sell", 30, 100), ("dividend", 15, 100)]:
            self.call("POST", "/api/transactions", json={**base, "action": action, "amount": amount})
            self.assertEqual(self.holding("000001")["holding_amount"], value)
        rows = self.call("GET", f"/api/transactions?type=fund&action=buy&keyword=000001&start_date={today}&end_date={today}")
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.call("GET", f"/api/transactions?start_date={_market_today()+timedelta(days=1)}"), [])
        self.call("POST", "/api/transactions", 422, json={**base, "action": "buy", "date": "invalid"})

    def test_core09_watch_search_analysis_add_and_delete(self):
        with patch("features.watchlist.service.search_stock", AsyncMock(return_value=[STOCK])), \
             patch("features.watchlist.service.search_fund", AsyncMock(return_value=[FUND])), \
             patch("features.watchlist.service.analyze_stock", AsyncMock(return_value={"kline": [{"close": 12}]})) as stock, \
             patch("features.watchlist.service.analyze_fund", AsyncMock(return_value={"fund": FUND})) as fund:
            self.assertEqual(self.call("GET", "/api/watchlist/search?keyword=test")[0]["code"], "sh600036")
            self.assertEqual(self.call("GET", "/api/watchlist/search?keyword=test&type=fund")[0]["code"], "000001")
            row = self.call("POST", "/api/watchlist", json={"type": "stock", "code": "600036"})
            self.call("POST", "/api/watchlist", 400, json={"type": "stock", "code": "sh600036"})
            self.assertEqual(self.call("GET", "/api/watchlist")[0]["market"]["price"], 12)
            self.assertEqual(self.call("GET", "/api/watchlist/stock/600036.SH/analysis?days=20")["kline"][0]["close"], 12)
            stock.assert_awaited_once_with("sh600036", days=20)
            self.call("GET", "/api/watchlist/stock/600036/analysis?days=19", 422)
            self.call("GET", "/api/watchlist/stock/600036/analysis?days=201", 422)
            stock.return_value = {}
            self.call("GET", "/api/watchlist/stock/600036/analysis", 404)
            self.assertEqual(self.call("GET", "/api/watchlist/fund/000001.of/analysis")["fund"], FUND)
            fund.assert_awaited_once_with("000001")
            self.call("DELETE", f"/api/watchlist/{row['id']}")
            self.call("DELETE", f"/api/watchlist/{row['id']}", 404)

    def test_core10_strategy_filters_daily_fallback_and_presets(self):
        universe = [STOCK, {**STOCK, "code": "sh600000", "pe": 99, "roe": 2},
                    {**STOCK, "code": "sz300750", "price": 0, "pe": 999}]
        with patch("features.strategy.service.get_eastmoney_stocks", AsyncMock(return_value=universe)) as east, \
             patch("features.strategy.service._fetch_pool", AsyncMock(return_value=[STOCK])) as pool:
            result = self.call("GET", "/api/strategy/screen?pe_max=15&pb_max=2&roe_min=10&change_min=1&change_max=10&market_cap_min=200&market_cap_max=400&turnover_min=1&turnover_max=3")
            self.assertEqual([s["code"] for s in result["stocks"]], ["sh600036"])
            self.assertEqual((result["source"], result["universe_size"]), ("eastmoney", 3))
            daily = self.call("GET", "/api/strategy/daily")
            recommendations = daily["recommendations"]
            self.assertEqual((len(recommendations), daily["universe_size"]), (2, 3))
            self.assertGreaterEqual(recommendations[0]["quality_score"], recommendations[1]["quality_score"])
            east.return_value = []
            # Fallback rejects ROE filters explicitly instead of silently ignoring roe_min.
            self.call("GET", "/api/strategy/screen?roe_min=90", 503)
            fallback = self.call("GET", "/api/strategy/screen?pe_max=15")
            self.assertEqual((fallback["source"], fallback["total"], fallback["universe_size"]), ("tencent_pool", 1, 1))
            pool.return_value = []
            self.call("GET", "/api/strategy/screen?pe_max=15", 503)
            self.call("GET", "/api/strategy/daily", 503)
        preset = self.call("POST", "/api/strategy/presets", json={"name": "测试策略", "settings": {"pe_max": 12}})
        self.assertEqual(self.call("GET", "/api/strategy/presets")[0]["settings"], {"pe_max": 12})
        self.call("POST", "/api/strategy/presets", 400, json={"name": " ", "settings": {}})
        self.call("DELETE", f"/api/strategy/presets/{preset['id']}")
        self.call("DELETE", f"/api/strategy/presets/{preset['id']}", 404)

    def test_core11_stock_and_fund_analysis_compute_with_fixture_feeds(self):
        bars = [{"date": f"2025-01-{i:02}", "open": i, "close": i, "volume": 100}
                for i in range(1, 26)]
        with patch("features.market.analysis.fetch_stock", AsyncMock(return_value=STOCK)), \
             patch("features.market.analysis.get_stock_kline", AsyncMock(return_value=bars)) as kline:
            result = asyncio.run(analyze_stock("600036", 20))
            kline.assert_awaited_once_with("sh600036", 45)
            self.assertEqual(len(result["kline"]), 20)
            self.assertEqual([result[key][-1] for key in ("ma5", "ma10", "ma20")], [23, 20.5, 15.5])
            self.assertTrue(0 <= result["score"] <= 100 and result["signals"])
        history = [{"nav": float(n), "change_pct": 1.0} for n in range(1, 11)]
        with patch("features.market.analysis.fetch_fund", AsyncMock(return_value=FUND)), \
             patch("features.market.analysis.fetch_fund_history", AsyncMock(return_value=history)), \
             patch("features.market.analysis.fetch_fund_flow", AsyncMock(return_value={"flow": 1})):
            result = asyncio.run(analyze_fund("000001.OF"))
        self.assertEqual((result["code"], result["avg_nav_5d"], result["avg_nav_10d"]), ("000001", 3, 5.5))
        self.assertEqual(result["flow"], {"flow": 1})
        self.assertTrue(1 <= result["score"] <= 10 and result["suggestion"])

    def test_def01_trade_action_must_be_valid(self):
        self.call("POST", "/api/transactions", 422,
                  json={"type": "stock", "code": "600036", "action": "invalid", "date": date.today().isoformat()})

    def test_def02_holding_type_must_be_valid(self):
        self.call("POST", "/api/portfolio", 422, json={"type": "invalid", "code": "123"})

    def test_def03_oversell_must_not_mark_full_trade_synced(self):
        base = {"type": "stock", "code": "600036", "date": _market_today().isoformat(), "price": 10, "sync_portfolio": True}
        original = self.call("POST", "/api/transactions", json={**base, "action": "buy", "shares": 10})
        holding = self.holding("sh600036")
        error = self.call("POST", "/api/transactions", 409, json={**base, "action": "sell", "shares": 20})
        self.assertIn("当前可卖 10 股，申请卖出 20 股", error["detail"])
        self.assertEqual(self.holding("sh600036"), holding)
        self.assertEqual(self.call("GET", "/api/transactions"), [original])

    def test_def04_sync_failure_leaves_no_partial_transaction(self):
        trade = {"type": "stock", "code": "600036", "date": "2025-01-02",
                 "action": "buy", "shares": 10, "price": 10, "sync_portfolio": True}
        def fail_after_writing(body, db):
            _sync_to_portfolio(body, db)
            db.flush()
            raise RuntimeError("fixture")

        with patch("features.transactions.service._sync_to_portfolio", side_effect=fail_after_writing):
            self.call("POST", "/api/transactions", 500, json=trade)
        self.assertEqual(self.call("GET", "/api/transactions"), [])
        self.assertEqual(self.call("GET", "/api/portfolio")["holdings"], [])

    def sale(self, **changes):
        return {"type": "stock", "code": "600036", "action": "sell", "price": 10, "shares": 8,
                "date": _market_today().isoformat(), "sync_portfolio": True, **changes}

    def seed_stock(self, shares=10):
        self.call("POST", "/api/portfolio", json={"type": "stock", "code": "600036", "shares": shares})

    def concurrent_calls(self, method, *requests):
        start = Barrier(len(requests))

        def send(request):
            path, arguments = request
            start.wait(timeout=5)
            return self.request(method, path, **arguments)

        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            return list(pool.map(send, requests))

    def test_synced_trade_rejects_edit_delete_and_atomic_bulk_delete(self):
        path = "/api/transactions"
        trade = self.sale(action="buy", shares=100)
        draft = self.call("POST", path, json={**trade, "sync_portfolio": False})
        first = self.call("POST", path, json=trade)
        second = self.call("POST", path, json=trade)
        expected = "SYNCED_TRANSACTION_IMMUTABLE"
        self.assertEqual(self.call("DELETE", f"{path}/{second['id']}", 409)["code"], expected)
        self.assertEqual(self.call("PUT", f"{path}/{second['id']}", 409, json={**trade, "shares": 2})["code"], expected)
        self.assertEqual(self.call("POST", f"{path}/bulk-delete", 409,
                                   json={"ids": [draft["id"], second["id"]]})["code"], expected)
        self.assertEqual(self.call("POST", f"{path}/bulk-delete", 404,
                                   json={"ids": [draft["id"], second["id"] + 1]})["detail"], "记录不存在")
        self.assertEqual({row["id"] for row in self.call("GET", path)}, {draft["id"], first["id"], second["id"]})
        self.assertEqual(self.holding("sh600036")["shares"], 200)
        self.assertEqual(self.call("POST", f"{path}/bulk-delete",
                                   json={"ids": [draft["id"], draft["id"]]}), {"deleted": 1})
        self.assertEqual(len(self.call("GET", path)), 2)

    def test_reversal_restores_holdings_audits_and_invalidates_day_evidence(self):
        path = "/api/transactions"
        first = self.call("POST", path, json=self.sale(action="buy", shares=100))
        second = self.call("POST", path, json=self.sale(action="buy", shares=100, price=20))
        holding = self.holding("sh600036")
        self.call("PUT", f"/api/portfolio/{holding['id']}/stock-day", json={
            "opening_shares": 0, "trade_date": _market_today().isoformat(), "confirmed": True,
        })
        self.assertEqual(self.holding("sh600036")["day_profit"], -600)
        url = f"{path}/{second['id']}/reversal"
        self.call("POST", url, 422, json={"reason": "   "})
        self.call("POST", url, 422, json={"reason": "更正"}, headers={"Idempotency-Key": "invalid"})
        headers = {"Idempotency-Key": str(uuid4())}
        reason = {"reason": "重复录入"}
        receipt = self.call("POST", url, json=reason, headers=headers)
        self.assertEqual(self.call("POST", url, json=reason, headers=headers), receipt)
        self.call("POST", url, 409, json={"reason": "更正"}, headers=headers)
        self.assertEqual(self.call("POST", url, 409, json=reason)["code"], "TRADE_ALREADY_REVERSED")
        audit = self.call("GET", url)
        self.assertEqual((audit["actor"], audit["reason"], audit["request_id"]),
                         ("local-owner", reason["reason"], headers["Idempotency-Key"]))
        self.assertEqual((audit["before"]["shares"], audit["after"]["shares"]), (200, 100))
        self.assertEqual(len(audit["audit"]["invalidated_yield_evidence"]), 1)
        self.assertEqual(audit["audit"]["replayed"], [{"transaction_id": first["id"], "realized_profit": "0"}])
        holding = self.holding("sh600036")
        self.assertEqual((holding["shares"], holding["cost_price"], holding["realized_profit"]), (100, 10, 0))
        self.assertIsNone(holding["day_profit"])
        self.call("PUT", f"/api/portfolio/{holding['id']}/stock-day", json={
            "opening_shares": 0, "trade_date": _market_today().isoformat(), "confirmed": True,
        })
        self.assertEqual(self.holding("sh600036")["day_profit"], 200)
        rows = self.call("GET", path)
        self.assertEqual(rows[1], first)
        self.assertFalse(rows[0]["can_reverse"])
        self.assertEqual(rows[0]["reversal"]["id"], receipt["id"])
        self.assertEqual({key: rows[0][key] for key in second if key != "can_reverse"},
                         {key: second[key] for key in second if key != "can_reverse"})
        self.call("DELETE", f"{path}/{second['id']}", 409)

    def test_reversal_replays_later_sell_and_reports_conflicting_trade(self):
        path = "/api/transactions"
        yesterday = (_market_today() - timedelta(days=1)).isoformat()
        first = self.call("POST", path, json=self.sale(action="buy", shares=100, date=yesterday))
        second = self.call("POST", path, json=self.sale(action="buy", shares=50, price=20))
        sold = self.call("POST", path, json=self.sale(price=30, shares=70, fee=2))
        previous = self.holding("sh600036")
        self.assertEqual(previous["realized_profit"], 1164.67)
        conflict = self.call("POST", f"{path}/{first['id']}/reversal", 409, json={"reason": "冲突"})
        self.assertEqual(conflict["code"], "TRADE_REPLAY_CONFLICT")
        self.assertIn(f"#{sold['id']}", conflict["detail"])
        self.assertEqual(self.holding("sh600036"), previous)
        self.call("GET", f"{path}/{first['id']}/reversal", 404)
        self.call("POST", f"{path}/{second['id']}/reversal", json={"reason": "重算"})
        current = self.holding("sh600036")
        self.assertEqual((current["shares"], current["cost_price"], current["realized_profit"]), (30, 10, 1398))

    def test_reversal_concurrent_requests_and_audit_failure_rollback(self):
        path = "/api/transactions"
        trade = self.call("POST", path, json=self.sale(action="buy", shares=20))
        url = f"{path}/{trade['id']}/reversal"
        reason = {"reason": "撤销重复建仓"}
        headers = {"Idempotency-Key": str(uuid4())}

        holding = self.holding("sh600036")
        self.call("PUT", f"/api/portfolio/{holding['id']}/stock-day", json={
            "opening_shares": 0, "trade_date": _market_today().isoformat(), "confirmed": True,
        })
        baseline = self.holding("sh600036")
        self.assertEqual(baseline["day_profit"], 40)

        def broken_audit(db, event):
            db.add(event)
            db.flush()
            raise RuntimeError("audit write failed")

        with patch("features.transactions.repository.add_reversal", side_effect=broken_audit):
            self.call("POST", url, 500, json=reason, headers=headers)
        self.call("GET", url, 404)
        self.assertEqual(self.holding("sh600036"), baseline)
        responses = self.concurrent_calls("POST",
            (url, {"json": reason, "headers": headers}),
            (url, {"json": reason, "headers": headers}),
            (url, {"json": reason, "headers": {"Idempotency-Key": str(uuid4())}}),
        )
        successful = [r.json() for r in responses if r.status_code == 200]
        self.assertTrue(successful)
        self.assertTrue(all(r == successful[0] for r in successful))
        self.assertTrue(all(r.status_code in (200, 409) for r in responses))
        self.assertEqual(len({r.json()["id"] for r in responses if r.status_code == 200}), 1)
        self.assertEqual(self.call("GET", "/api/portfolio")["holdings"], [])
        self.assertEqual(len(self.call("GET", path)), 1)
        with SessionLocal() as db:
            self.assertEqual(db.query(TradeLedgerEvent).filter_by(operation="reverse").count(), 1)

    def test_reversal_and_concurrent_sale_are_serialized_per_asset(self):
        path = "/api/transactions"
        buy = self.call("POST", path, json=self.sale(action="buy", shares=100))
        url = f"{path}/{buy['id']}/reversal"
        reversal, sale = self.concurrent_calls("POST",
            (url, {"json": {"reason": "并发撤销"}}),
            (path, {"json": self.sale(shares=70)}),
        )
        self.assertEqual(sorted([reversal.status_code, sale.status_code]), [200, 409])
        if sale.status_code == 200:
            self.assertEqual(reversal.json()["code"], "TRADE_REPLAY_CONFLICT")
            self.assertEqual(self.holding("sh600036")["shares"], 30)
        else:
            self.assertEqual(self.call("GET", "/api/portfolio")["holdings"], [])

    def test_reversal_funds_and_unverified_baselines(self):
        path = "/api/transactions"
        purchase = self.sale(type="fund", code="000001", action="buy", amount=100)
        first = self.call("POST", path, json=purchase)
        second = self.call("POST", path, json={**purchase, "amount": 50})
        self.call("POST", path, json={**purchase, "action": "sell", "amount": 30})
        self.call("POST", f"{path}/{second['id']}/reversal", json={"reason": "申购重复"})
        holding = self.holding("000001")
        self.assertEqual((holding["holding_amount"], holding["realized_profit"]), (70, 0))
        self.call("PUT", f"/api/portfolio/{holding['id']}", json={"holding_amount": 75})
        error = self.call("POST", f"{path}/{first['id']}/reversal", 409, json={"reason": "手工调整后尝试"})
        self.assertEqual(error["code"], "TRADE_REPLAY_UNVERIFIED")
        self.assertEqual(self.holding("000001")["holding_amount"], 75)

    def test_concurrent_sync_and_delete_choose_one_consistent_result(self):
        path = "/api/transactions"
        trade = self.sale(action="buy", shares=100, sync_portfolio=False)
        for bulk in (False, True):
            with self.subTest(bulk=bulk):
                draft = self.call("POST", path, json=trade)
                url = f"{path}/{draft['id']}"
                start = Barrier(2)

                def sync():
                    start.wait(timeout=5)
                    return self.request("POST", url + "/sync")

                def delete():
                    start.wait(timeout=5)
                    if bulk:
                        return self.request("POST", path + "/bulk-delete", json={"ids": [draft["id"]]})
                    return self.request("DELETE", url)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    sync_result, delete_result = (future.result() for future in
                                                  (pool.submit(sync), pool.submit(delete)))
                state = {row["id"]: row for row in self.call("GET", path)}
                if sync_result.status_code == 200:
                    self.assertEqual(delete_result.status_code, 409)
                    self.assertEqual(delete_result.json()["code"], "SYNCED_TRANSACTION_IMMUTABLE")
                    self.assertTrue(state[draft["id"]]["sync_portfolio"])
                else:
                    self.assertEqual((sync_result.status_code, delete_result.status_code), (404, 200))
                    self.assertNotIn(draft["id"], state)
                holdings = self.call("GET", "/api/portfolio")["holdings"]
                self.assertEqual(sum(row["shares"] for row in holdings), len(state) * 100)
    def test_sell01_concurrent_new_sells_keep_only_one_success(self):
        self.seed_stock()
        responses = self.concurrent_calls("POST",
            ("/api/transactions", {"json": self.sale()}),
            ("/api/transactions", {"json": self.sale(code="600036.SH")}),
        )
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409], [r.text for r in responses])
        rejected = next(r for r in responses if r.status_code == 409)
        self.assertIn("当前可卖 2 股，申请卖出 8 股", rejected.json()["detail"])
        self.assertEqual(self.holding("sh600036")["shares"], 2)
        records = self.call("GET", "/api/transactions")
        self.assertEqual([(row["shares"], row["sync_portfolio"]) for row in records], [(8, True)])

    def test_sell02_repeated_and_competing_manual_sync(self):
        self.seed_stock()
        first = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        second = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        self.assertFalse(first["sync_portfolio"])
        responses = self.concurrent_calls("POST",
            (f"/api/transactions/{first['id']}/sync", {}),
            (f"/api/transactions/{second['id']}/sync", {}),
        )
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
        rows = self.call("GET", "/api/transactions")
        self.assertEqual(sum(row["sync_portfolio"] for row in rows), 1)
        winner = next(row for row in rows if row["sync_portfolio"])
        self.call("POST", f"/api/transactions/{winner['id']}/sync", 400)
        self.assertEqual(self.holding("sh600036")["shares"], 2)

    def test_sell06_same_transaction_cannot_sync_twice_concurrently(self):
        self.seed_stock(20)
        entry = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        path = f"/api/transactions/{entry['id']}/sync"
        responses = self.concurrent_calls("POST", (path, {}), (path, {}))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 400])
        self.assertEqual(self.holding("sh600036")["shares"], 12)

    def test_sell07_manual_sync_failure_rolls_back_synced_flag(self):
        self.seed_stock()
        entry = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        path = f"/api/transactions/{entry['id']}/sync"
        headers = {"Idempotency-Key": str(uuid4())}
        reached_flush = []

        def fail_after_sync_flush(db, _flush_context):
            if any(isinstance(row, Transaction) and row.id == entry["id"] and row.sync_portfolio
                   for row in db.dirty):
                reached_flush.append(True)
                raise RuntimeError("fixture: manual sync failed after SQL flush")

        event.listen(SessionLocal.class_, "after_flush", fail_after_sync_flush)
        try:
            self.call("POST", path, 500, headers=headers)
        finally:
            event.remove(SessionLocal.class_, "after_flush", fail_after_sync_flush)
        self.assertEqual(reached_flush, [True])
        self.assertEqual(self.call("GET", "/api/transactions"), [entry])
        self.assertEqual(self.holding("sh600036")["shares"], 10)
        with SessionLocal() as db:
            self.assertIsNone(db.get(TransactionRequest, (ACCOUNT_ID, headers["Idempotency-Key"])))
        self.call("POST", path, headers=headers)
        records = self.call("GET", "/api/transactions")
        self.assertEqual([(row["id"], row["sync_portfolio"]) for row in records], [(entry["id"], True)])
        self.assertEqual(self.holding("sh600036")["shares"], 2)

    def test_sell03_historical_sale_is_ledger_only(self):
        self.seed_stock()
        trade = self.sale(date=(_market_today()-timedelta(days=1)).isoformat())
        result = self.call("POST", "/api/transactions", 409, json=trade)
        self.assertIn("历史持仓无法核验", result["detail"])
        self.assertEqual(self.call("GET", "/api/transactions"), [])
        entry = self.call("POST", "/api/transactions", json={**trade, "sync_portfolio": False})
        self.call("POST", f"/api/transactions/{entry['id']}/sync", 409)
        self.assertFalse(self.call("GET", "/api/transactions")[0]["sync_portfolio"])
        self.assertEqual(self.holding("sh600036")["shares"], 10)

    def test_sell04_non_positive_precision_and_missing_holding(self):
        self.seed_stock()
        for shares in (0, -1, 0.12345):
            self.call("POST", "/api/transactions", 422, json=self.sale(shares=shares, amount=80))
        self.call("POST", "/api/transactions", 409, json=self.sale(code="600900"))
        self.call("POST", "/api/transactions", 409, json=self.sale(shares=20, sync_portfolio=False))
        self.assertEqual(self.call("GET", "/api/transactions"), [])
        sold = self.call("POST", "/api/transactions", json=self.sale(shares=10))
        self.assertTrue(sold["sync_portfolio"])
        self.assertEqual(self.holding("sh600036")["shares"], 0)

    def test_sell05_fund_oversell_and_exact_sale(self):
        self.call("POST", "/api/portfolio", json={"type": "fund", "code": "000001", "holding_amount": 10})
        trade = self.sale(type="fund", code="000001", amount=20, shares=None)
        self.call("POST", "/api/transactions", 409, json=trade)
        self.assertEqual(self.holding("000001")["holding_amount"], 10)
        self.call("POST", "/api/transactions", json={**trade, "amount": 10})
        self.assertEqual(self.holding("000001")["holding_amount"], 0)

    def test_idem01_same_request_replays_original_and_different_keys_can_repeat_trade(self):
        self.seed_stock(30)
        path = "/api/transactions"
        headers = {"Idempotency-Key": str(uuid4())}
        first = self.call("POST", path, headers=headers, json=self.sale())
        replay = self.call("POST", path, headers=headers, json=self.sale(code="600036.SH"))
        self.assertEqual(replay, first)
        self.call("POST", path, 409, headers=headers, json=self.sale(shares=9))
        second = self.call("POST", path, headers={"Idempotency-Key": str(uuid4())}, json=self.sale())
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.holding("sh600036")["shares"], 14)

    def test_idem02_concurrent_same_request_only_applies_once(self):
        self.seed_stock()
        arguments = {"headers": {"Idempotency-Key": str(uuid4())}, "json": self.sale()}
        responses = self.concurrent_calls("POST", ("/api/transactions", arguments), ("/api/transactions", arguments))
        self.assertEqual([r.status_code for r in responses], [200, 200], [r.text for r in responses])
        self.assertEqual(responses[0].json(), responses[1].json())
        self.assertEqual(self.holding("sh600036")["shares"], 2)
        self.assertEqual(len(self.call("GET", "/api/transactions")), 1)

    def test_idem03_failed_request_rolls_back_claim_holding_and_ledger(self):
        self.seed_stock()
        headers = {"Idempotency-Key": str(uuid4())}
        with patch("features.transactions.service.trade_result", side_effect=RuntimeError("fixture")):
            self.call("POST", "/api/transactions", 500, headers=headers, json=self.sale())
        self.assertEqual(self.holding("sh600036")["shares"], 10)
        self.assertEqual(self.call("GET", "/api/transactions"), [])
        with SessionLocal() as db:
            self.assertEqual(db.query(TransactionRequest).count(), 0)
        self.call("POST", "/api/transactions", headers=headers, json=self.sale())
        self.assertEqual(self.holding("sh600036")["shares"], 2)

    def test_idem04_manual_sync_replay_and_cross_operation_conflict(self):
        self.seed_stock()
        first = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        second = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        headers = {"Idempotency-Key": str(uuid4())}
        path = f"/api/transactions/{first['id']}/sync"
        responses = self.concurrent_calls("POST", (path, {"headers": headers}), (path, {"headers": headers}))
        self.assertEqual([r.status_code for r in responses], [200, 200])
        self.assertEqual([r.json() for r in responses], [{"ok": True}, {"ok": True}])
        self.call("POST", f"/api/transactions/{second['id']}/sync", 409, headers=headers)
        self.call("POST", "/api/transactions", 409, headers=headers, json=self.sale())
        self.assertEqual(self.holding("sh600036")["shares"], 2)

    def test_idem05_invalid_key_and_replay_after_record_delete(self):
        self.seed_stock()
        path = "/api/transactions"
        self.call("POST", path, 422, headers={}, json=self.sale())
        self.call("POST", path, 422, headers={"Idempotency-Key": "not-a-uuid"}, json=self.sale())
        self.assertEqual(self.holding("sh600036")["shares"], 10)
        headers = {"Idempotency-Key": str(uuid4())}
        trade = self.sale(sync_portfolio=False)
        first = self.call("POST", path, headers=headers, json=trade)
        self.call("DELETE", f"{path}/{first['id']}")
        self.assertEqual(self.call("POST", path, headers=headers, json=trade), first)
        self.assertEqual(self.call("GET", path), [])
        self.assertEqual(self.holding("sh600036")["shares"], 10)

    def test_idem06_request_ids_are_namespaced_by_database_account(self):
        self.seed_stock()
        request_id = str(uuid4())
        with SessionLocal.begin() as db:
            db.add(TransactionRequest(account_id="other-fixture-ledger", request_id=request_id,
                                      fingerprint="f" * 64, response={"other_account": True}))
        result = self.call("POST", "/api/transactions", json=self.sale(), headers={"Idempotency-Key": request_id})
        self.assertTrue(result["sync_portfolio"])
        with SessionLocal() as db:
            self.assertEqual(db.query(TransactionRequest).filter_by(request_id=request_id).count(), 2)

    def test_rules01_required_fields_per_action(self):
        stock = {**self.sale(), "sync_portfolio": False}
        for invalid in ({"action": None}, {"action": "buying"}, {"shares": None}, {"shares": 0},
                        {"price": None}, {"price": -1}, {"fee": -1}, {"shares": True}):
            self.call("POST", "/api/transactions", 422, json={**stock, **invalid})
        omitted = dict(stock)
        del omitted["action"]
        self.call("POST", "/api/transactions", 422, json=omitted)
        dividend = {**stock, "action": "dividend", "price": None, "shares": None, "amount": 25}
        self.call("POST", "/api/transactions", 422, json={**dividend, "amount": 0})
        self.call("POST", "/api/transactions", 422, json={**dividend, "fee": 26})
        result = self.call("POST", "/api/transactions", json=dividend)
        self.assertEqual((result["action"], result["shares"], result["amount"]), ("dividend", None, 25))
        self.call("POST", "/api/transactions", json={**dividend, "shares": 0, "price": 0})
        fund = {**stock, "type": "fund", "code": "000001", "action": "buy", "price": None, "shares": None}
        self.call("POST", "/api/transactions", 422, json=fund)
        self.call("POST", "/api/transactions", json={**fund, "amount": 100})

    def test_rules02_edit_validates_same_rules_and_protects_synced_record(self):
        self.seed_stock()
        unsynced = self.call("POST", "/api/transactions", json=self.sale(sync_portfolio=False))
        path = f"/api/transactions/{unsynced['id']}"
        self.call("PUT", path, 422, json=self.sale(action="unknown"))
        self.call("PUT", path, 422, json=self.sale(price=None))
        self.assertEqual(self.call("GET", "/api/transactions")[0], unsynced)
        headers = {"Idempotency-Key": str(uuid4())}
        edited = self.call("PUT", path, headers=headers, json=self.sale(shares=3))
        self.assertEqual((edited["shares"], edited["sync_portfolio"]), (3, True))
        self.assertEqual(self.call("PUT", path, headers=headers, json=self.sale(shares=3)), edited)
        self.call("PUT", path, 409, json=self.sale(shares=1))
        self.assertEqual(self.holding("sh600036")["shares"], 7)

    def test_rules03_import_rejects_invalid_batch_and_rolls_back_late_failure(self):
        self.seed_stock()
        path = "/api/transactions/import"
        invalid = self.call("POST", path, 422, json={"transactions": [self.sale(), self.sale(action="unknown")]})
        self.assertEqual(invalid["detail"][0]["loc"][-2:], [1, "action"])
        self.call("POST", path, 409, json={"transactions": [self.sale(shares=8), self.sale(shares=8)]})
        self.assertEqual(self.holding("sh600036")["shares"], 10)
        self.assertEqual(self.call("GET", "/api/transactions"), [])
        headers = {"Idempotency-Key": str(uuid4())}
        body = {"transactions": [self.sale(shares=6), self.sale(shares=4)]}
        result = self.call("POST", path, headers=headers, json=body)
        self.assertEqual(len(result["transactions"]), 2)
        self.assertEqual(self.call("POST", path, headers=headers, json=body), result)
        self.assertEqual(self.holding("sh600036")["shares"], 0)

    def test_rules04_constraints_reject_insert_and_update_outside_api(self):
        with self.assertRaises(IntegrityError), SessionLocal.begin() as db:
            db.execute(text("INSERT INTO transactions(type, code, action, date) VALUES ('stock', 'a', 'invalid', '2025-01-01')"))
        entry = self.call("POST", "/api/transactions", json=self.sale(action="buy", sync_portfolio=False))
        with self.assertRaises(IntegrityError), SessionLocal.begin() as db:
            db.execute(text("UPDATE transactions SET action = 'invalid' WHERE id = :id"), {"id": entry["id"]})
        self.assertEqual(self.call("GET", "/api/transactions")[0]["action"], "buy")

    def test_rules05_startup_protects_legacy_table_without_rewriting_rows(self):
        with tempfile.TemporaryDirectory() as path:
            legacy = create_engine(f"sqlite:///{path}/legacy.db")
            try:
                with legacy.begin() as conn:
                    conn.exec_driver_sql("CREATE TABLE transactions (id INTEGER PRIMARY KEY, action TEXT NOT NULL, type TEXT NOT NULL)")
                    conn.exec_driver_sql("INSERT INTO transactions VALUES (1, 'legacy', 'stock')")
                    conn.exec_driver_sql("CREATE TABLE holdings (id INTEGER PRIMARY KEY, type TEXT NOT NULL)")
                    conn.exec_driver_sql("INSERT INTO holdings VALUES (1, 'legacy_asset')")
                with patch("database.engine", legacy):
                    init_db()
                    init_db()
                with self.assertRaises(IntegrityError), legacy.begin() as conn:
                    conn.exec_driver_sql("INSERT INTO transactions VALUES (2, 'invalid', 'stock')")
                with self.assertRaises(IntegrityError), legacy.begin() as conn:
                    conn.exec_driver_sql("INSERT INTO holdings VALUES (2, 'unknown')")
                with legacy.begin() as conn:
                    self.assertEqual(conn.exec_driver_sql("SELECT type FROM holdings").scalar_one(), "legacy_asset")
                    self.assertEqual(conn.exec_driver_sql("SELECT action FROM transactions").scalar_one(), "legacy")
                    conn.exec_driver_sql("UPDATE transactions SET action = 'dividend' WHERE id = 1")
                    self.assertEqual(conn.exec_driver_sql("SELECT action FROM transactions").scalar_one(), "dividend")
            finally:
                legacy.dispose()

    def test_asset01_invalid_type_rejected_on_all_writes_and_csv_is_atomic(self):
        self.call("POST", "/api/watchlist", 422, json={"type": "unknown", "code": "600036"})
        self.call("GET", "/api/watchlist/search?keyword=x&type=unknown", 422)
        self.call("POST", "/api/transactions", 422, json=self.sale(type="unknown"))
        valid = self.call("POST", "/api/portfolio", json={"type": "stock", "code": "600036", "shares": 3})
        self.call("PUT", f"/api/portfolio/{valid['id']}", 422, json={"type": "unknown"})
        self.call("PUT", f"/api/portfolio/{valid['id']}", 409, json={"type": "fund"})
        response = self.call("POST", "/api/portfolio/import", 422, files={
            "file": ("holdings.csv", b"type,code,shares\nstock,600036,10\nunknown,600900,10", "text/csv"),
        })
        self.assertIn("第 3 行", response["detail"])
        self.assertEqual(self.holding("sh600036")["shares"], 3)

    def test_stock_day_uses_opening_and_all_confirmed_trades(self):
        today = _market_today().isoformat()
        scenarios = (
            ("首次买入", 0, [("buy", 100, 10, 2)], 100, 198),
            ("历史仓位加仓", 100, [("buy", 100, 10, 0)], 200, 300),
            ("部分卖出", 100, [("sell", 30, 12, 2)], 70, 98),
            ("全部卖出", 100, [("sell", 100, 12, 2)], 0, 98),
            ("当日买卖", 0, [("buy", 100, 10, 2), ("sell", 40, 11.5, 1)], 60, 177),
            ("多笔不同价格", 100, [("buy", 20, 8, 1), ("buy", 80, 10.5, 2)], 200, 297),
        )
        for index, (case, opening, trades, closing, expected) in enumerate(scenarios):
            with self.subTest(case=case):
                code = f"60003{index}"
                if opening:
                    self.call("POST", "/api/portfolio", json={
                        "type": "stock", "code": code, "shares": opening, "cost_price": 9,
                    })
                for action, shares, price, fee in trades:
                    self.call("POST", "/api/transactions", json={
                        "type": "stock", "code": code, "date": today, "action": action,
                        "shares": shares, "price": price, "fee": fee, "sync_portfolio": True,
                    })
                symbol = "sh" + code
                with patch("features.portfolio.service.fetch_stocks", AsyncMock(return_value={
                    symbol: {**STOCK, "quote_time": datetime.now(CHINA_TIME).strftime("%Y%m%d%H%M%S")},
                })):
                    holding = self.holding(symbol)
                    self.assertEqual(holding["shares"], closing)
                    self.assertIsNone(holding["day_profit"])
                    self.call("PUT", f"/api/portfolio/{holding['id']}/stock-day", json={
                        "opening_shares": opening, "trade_date": today, "confirmed": True,
                    })
                    self.assertEqual(self.holding(symbol)["day_profit"], expected)

    def test_stock_day_becomes_unavailable_on_trade_change_or_next_day(self):
        market_now = datetime.now(CHINA_TIME)
        today = market_now.date().isoformat()
        trade = {"type": "stock", "code": "600036", "date": today, "action": "buy",
                 "shares": 10, "price": 10, "sync_portfolio": True}
        self.call("POST", "/api/transactions", json=trade)
        holding = self.holding("sh600036")
        url = f"/api/portfolio/{holding['id']}/stock-day"
        body = {"opening_shares": 0, "trade_date": today, "confirmed": True}
        quote = {"sh600036": {**STOCK, "quote_time": market_now.strftime("%Y%m%d%H%M%S")}}
        with patch("features.portfolio.service.fetch_stocks", AsyncMock(return_value=quote)):
            self.call("PUT", url, 422, json={**body, "opening_shares": 1})
            self.call("PUT", url, json=body)
            self.assertEqual(self.holding("sh600036")["day_profit"], 20)
            quote["sh600036"]["price"] = 13
            self.assertEqual(self.holding("sh600036")["day_profit"], 30)
            quote["sh600036"]["prev_close"] = 12
            self.assertIsNone(self.holding("sh600036")["day_profit"])
            quote["sh600036"].update(price=12, prev_close=11)
            tomorrow = market_now + timedelta(days=1)
            with patch("features.portfolio.valuation_service.datetime", wraps=datetime) as clock:
                clock.now.return_value = tomorrow
                self.assertIsNone(self.holding("sh600036")["day_profit"])
                quote["sh600036"]["quote_time"] = tomorrow.strftime("%Y%m%d%H%M%S")
                self.assertIsNone(self.holding("sh600036")["day_profit"])
            quote["sh600036"]["quote_time"] = market_now.strftime("%Y%m%d%H%M%S")
            pending = self.call("POST", "/api/transactions", json={**trade, "sync_portfolio": False})
            self.assertIsNone(self.holding("sh600036")["day_profit"])
            self.call("PUT", url, 422, json=body)
            self.call("POST", f"/api/transactions/{pending['id']}/sync")
            self.assertIsNone(self.holding("sh600036")["day_profit"])
            self.call("PUT", url, json=body)
            self.assertEqual(self.holding("sh600036")["day_profit"], 40)
            quote["sh600036"]["prev_close"] = None
            self.assertIsNone(self.holding("sh600036")["day_profit"])
            self.call("PUT", url, 409, json=body)

    def test_stock_day_dividend_requires_unadjusted_reference_confirmation(self):
        self.seed_stock(shares=100)
        today = _market_today().isoformat()
        self.call("POST", "/api/transactions", json={
            "type": "stock", "code": "600036", "date": today, "action": "dividend",
            "amount": 25, "fee": 1, "sync_portfolio": True,
        })
        holding = self.holding("sh600036")
        url = f"/api/portfolio/{holding['id']}/stock-day"
        body = {"opening_shares": 100, "trade_date": today, "confirmed": True}
        self.call("PUT", url, 422, json=body)
        self.call("PUT", url, json={**body, "include_cash_dividends": True})
        self.assertEqual(self.holding("sh600036")["day_profit"], 124)

    def test_fund_period_requires_evidence_and_separates_nav_dates(self):
        today = datetime.now(CHINA_TIME).date()

        def pair(end, start, current, previous):
            return {"nav_date": end.isoformat(), "previous_nav_date": start.isoformat(),
                    "nav": current, "previous_nav": previous}

        yesterday = today - timedelta(days=1)
        earlier = today - timedelta(days=2)
        stale = today - timedelta(days=8)
        feeds = {"000001": pair(today, yesterday, 1.1, 1.0),
                 "000002": pair(today, yesterday, .9, 1.0),
                 "000003": pair(yesterday, earlier, 1.0, 1.0),
                 "000004": {"nav_date": today.isoformat(), "est_change_pct": 10},
                 "000005": pair(stale, stale - timedelta(days=1), 1.1, 1.0)}
        ids = {}
        for code in feeds:
            entry = self.call("POST", "/api/portfolio", json={"type": "fund", "code": code,
                              "holding_amount": 110, "yield_rate": 0})
            ids[code] = entry["id"]
        with patch("features.portfolio.service.fetch_funds", AsyncMock(return_value=feeds)):
            self.assertIsNone(self.holding("000001")["day_profit"])
            self.assertEqual(self.holding("000001")["fund_amount_basis"], "registered_snapshot")
            self.assertIsNone(self.holding("000004")["day_profit"])
            self.assertEqual(self.holding("000005")["quote_status"], "stale")

            def save(code, basis, amount, status=200):
                quote = feeds[code]
                return self.call("PUT", f"/api/portfolio/{ids[code]}/fund-period", status, json={
                    "basis": basis, "amount": amount, "confirmed": True,
                    "nav_date": quote["nav_date"], "previous_nav_date": quote["previous_nav_date"],
                })

            save("000001", "closing_amount", 110)
            self.assertEqual(self.holding("000001")["day_profit"], 10)
            save("000002", "opening_amount", 100)
            self.assertEqual(self.holding("000002")["day_profit"], -10)
            save("000003", "closing_amount", 100)
            self.assertEqual(self.holding("000003")["day_profit"], 0)
            save("000005", "opening_amount", 100, 409)
            summary = self.call("GET", "/api/portfolio")["summary"]
            self.assertIsNone(summary["today_profit"])
            self.assertIsNone(summary["fund_today"])
            self.assertEqual(summary["fund_daily_missing_count"], 2)
            self.assertEqual(summary["fund_daily_by_date"][:2], [
                {"nav_date": today.isoformat(), "profit": 0, "missing_count": 3, "incomplete": True},
                {"nav_date": yesterday.isoformat(), "profit": 0, "missing_count": 4, "incomplete": True},
            ])
            # A restatement invalidates the stored pair rather than carrying forward stale evidence.
            feeds["000001"]["nav"] = 1.2
            self.assertIsNone(self.holding("000001")["day_profit"])

    def test_fund_period_confirmed_subscription_redemption_and_fees(self):
        today = datetime.now(CHINA_TIME).date().isoformat()
        prior = (datetime.now(CHINA_TIME).date() - timedelta(days=1)).isoformat()
        feeds = {"000001": {"nav_date": today, "previous_nav_date": prior, "nav": 1.1, "previous_nav": 1}}
        entry = self.call("POST", "/api/portfolio", json={"type": "fund", "code": "000001",
                          "holding_amount": 143, "yield_rate": 0})
        url = f"/api/portfolio/{entry['id']}/fund-period"
        base = {"nav_date": today, "previous_nav_date": prior, "basis": "shares",
                "opening_shares": 100, "closing_shares": 130, "confirmed": True}
        self.call("POST", "/api/transactions", json={"type": "fund", "code": "000001",
                  "date": today, "action": "buy", "amount": 56})
        subscription = {"action": "subscription", "effective_date": today, "shares": 50, "amount": 55, "fee": 1}
        redemption = {"action": "redemption", "effective_date": today, "shares": 20, "amount": 22, "fee": .5}
        with patch("features.portfolio.service.fetch_funds", AsyncMock(return_value=feeds)):
            self.call("PUT", url, 422, json={**base, "basis": "closing_amount", "amount": 143,
                                            "opening_shares": None, "closing_shares": None})
            self.call("PUT", url, 422, json={**base, "flows": [subscription]})
            self.call("PUT", url, 422, json={**base, "flows": [subscription, {**redemption, "effective_date": prior}]})
            self.call("PUT", url, json={**base, "flows": [subscription, redemption]})
            self.assertEqual(self.holding("000001")["day_profit"], 8.5)
            self.call("DELETE", f"/api/portfolio/{entry['id']}")
            with SessionLocal() as db:
                self.assertEqual(db.query(FundPeriod).count(), 0)

    def test_asset02_mix_valued_missing_and_real_zero(self):
        for item in ({"type": "stock", "code": "600036", "shares": 10, "cost_price": 8},
                     {"type": "stock", "code": "600900", "shares": 4, "cost_price": 10},
                     {"type": "fund", "code": "110011", "holding_amount": 100},
                     {"type": "fund", "code": "000001", "holding_amount": 0, "yield_rate": 0}):
            self.call("POST", "/api/portfolio", json=item)
        result = self.call("GET", "/api/portfolio")
        rows = {row["code"]: row for row in result["holdings"]}
        self.assertEqual(rows["000001"]["current_value"], 0)
        self.assertEqual(rows["000001"]["valuation_status"], "available")
        for code in ("sh600900", "110011"):
            for field in ("current_value", "total_profit", "day_profit", "weight_pct"):
                self.assertIsNone(rows[code][field])
        self.assertEqual(result["summary"]["total_assets"], 120)
        self.assertEqual(result["summary"]["total_profit"], 40)
        self.assertEqual(result["summary"]["total_profit_rate"], 50)
        self.assertEqual(result["summary"]["unvalued_count"], 2)
        self.assertEqual(result["summary"]["valuation_status"], "partial")

    def test_asset03_all_missing_has_null_totals_and_stale_quote_is_not_used(self):
        self.call("POST", "/api/portfolio", json={"type": "stock", "code": "600036", "shares": 5, "cost_price": 9})
        with patch("features.portfolio.service.fetch_stocks", AsyncMock(return_value={
            "sh600036": {**STOCK, "quote_time": "20010101153000"}
        })):
            result = self.call("GET", "/api/portfolio")
        self.assertEqual(result["holdings"][0]["quote_status"], "stale")
        for field in ("total_assets", "total_profit", "today_profit", "total_profit_rate"):
            self.assertIsNone(result["summary"][field])
        self.assertEqual(result["summary"]["total_cost"], 45)
        self.assertEqual(result["summary"]["valuation_status"], "missing")

    def test_asset04_direct_database_writes_affected_tables(self):
        for statement in (
            "INSERT INTO holdings(type,code) VALUES ('unknown','X')",
            "INSERT INTO watchlist(type,code) VALUES ('unknown','X')",
            "INSERT INTO transactions(type,code,action,date) VALUES ('unknown','X','buy','2025-01-01')",
        ):
            with self.assertRaises(IntegrityError), SessionLocal.begin() as db:
                db.execute(text(statement))

    def test_diagnostics_require_history_and_real_fund_data(self):
        from integrations.market.stocks import KlineSeries

        with patch("features.market.analysis.fetch_stock", AsyncMock(return_value=STOCK)), \
             patch("features.market.analysis.get_stock_kline", AsyncMock(return_value=KlineSeries(adjust=None))):
            missing_kline = asyncio.run(analyze_stock("600036", 60))
        self.assertEqual(missing_kline["data_status"], "partial")
        self.assertIn("kline", missing_kline["missing_data"])
        self.assertIsNone(missing_kline["score"])
        self.assertIsNone(missing_kline["position"])
        self.assertIsNone(missing_kline["five_day_flow"])
        self.assertNotIn("MA20", missing_kline["suggestion"])

        raw_bars = KlineSeries(
            [{"date": f"2025-01-{i:02}", "open": i, "close": i, "high": i, "low": i, "volume": 100} for i in range(1, 26)],
            adjust="raw",
        )
        with patch("features.market.analysis.fetch_stock", AsyncMock(return_value=STOCK)), \
             patch("features.market.analysis.get_stock_kline", AsyncMock(return_value=raw_bars)):
            raw_result = asyncio.run(analyze_stock("600036", 20))
        self.assertEqual(raw_result["kline_adjust"], "raw")
        self.assertEqual(raw_result["data_status"], "complete")

        with patch("features.market.analysis.fetch_fund", AsyncMock(return_value=None)), \
             patch("features.market.analysis.fetch_fund_history", AsyncMock(return_value=[])), \
             patch("features.market.analysis.fetch_fund_flow", AsyncMock(return_value={})):
            empty_fund = asyncio.run(analyze_fund("000001"))
        self.assertEqual(empty_fund["data_status"], "unavailable")
        self.assertIsNone(empty_fund["score"])
        self.assertNotIn("耐心持有", empty_fund["suggestion"])
        self.assertNotIn("盘中", empty_fund["suggestion"])

    def test_fund_history_placeholder_values_do_not_drop_valid_rows(self):
        from integrations.market import funds as fund_provider

        class FakeResponse:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def text(self, **_kwargs):
                return 'jQuery({"Data":{"LSJZList":[{"FSRQ":"2026-12-01","DWJZ":"1.2345","LJJZ":"--","JZZZL":"--"},{"FSRQ":"2026-11-30","DWJZ":"1.2000","LJJZ":"1.5000","JZZZL":"1.25"}]}})'

        class FakeSession:
            def get(self, *_args, **_kwargs):
                return FakeResponse()

        fund_provider._history_cache._store.clear()
        with patch.object(fund_provider, "get_http_session", AsyncMock(return_value=FakeSession())):
            rows = asyncio.run(fund_provider.fetch_fund_history("000001", 2))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["nav"], 1.2345)
        self.assertIsNone(rows[0]["acc_nav"])
        self.assertIsNone(rows[0]["change_pct"])
        self.assertEqual((rows[1]["nav"], rows[1]["change_pct"]), (1.2, 1.25))

    def test_strategy_vol_ratio_filter_and_validation_endpoints(self):
        universe = [
            {**STOCK, "code": "sh600036", "vol_ratio": 1.6},
            {**STOCK, "code": "sh600000", "vol_ratio": 0.4},
        ]
        with patch("features.strategy.service.get_eastmoney_stocks", AsyncMock(return_value=universe)), \
             patch("features.strategy.service._fetch_pool", AsyncMock(return_value=[])):
            result = self.call("GET", "/api/strategy/screen?vol_ratio_min=1.2")
        self.assertEqual([s["code"] for s in result["stocks"]], ["sh600036"])
        self.call("GET", "/api/transactions?start_date=not-a-date", 422)
        self.call("GET", "/api/transactions?start_date=2026-12-02&end_date=2026-12-01", 422)
        self.call("GET", "/api/market/stock/not-a-code", 422)
        self.call("GET", "/api/market/fund/not-a-code", 422)
        self.call("GET", "/api/watchlist/stock/not-a-code/analysis", 422)
        self.call("GET", "/api/watchlist/fund/not-a-code/analysis", 422)

    def test_eastmoney_provider_tokens_read_from_environment(self):
        from integrations.market import stocks as stock_provider

        captured = []

        class FakeResponse:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, **_kwargs):
                return {"QuotationCodeTable": {"Data": []}, "data": {"diff": []}}

        class FakeSession:
            def get(self, url, **kwargs):
                captured.append((url, kwargs.get("params", {})))
                return FakeResponse()

        stock_provider._screen_cache._store.clear()
        with patch.object(stock_provider, "get_http_session", AsyncMock(return_value=FakeSession())), \
             patch.dict(os.environ, {"EASTMONEY_SEARCH_TOKEN": "env-search-token", "EASTMONEY_CLIST_UT": "env-clist-ut"}):
            asyncio.run(stock_provider.search_stock("600036"))
            asyncio.run(stock_provider.get_eastmoney_stocks(page=1, page_size=10))
        self.assertEqual(captured[0][1].get("token"), "env-search-token")
        self.assertEqual(captured[1][1].get("ut"), "env-clist-ut")


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        engine.dispose()
        DB.cleanup()
