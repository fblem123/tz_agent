"""Opt-in integration test. Supply empty, disposable market DB and Redis databases."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import URLError
from urllib.request import Request, urlopen
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from celery.contrib.testing.worker import start_worker
from sqlalchemy import func, select

from market_service import main as market, tasks
from market_service.celery_app import app


@unittest.skipUnless(os.getenv("MARKET_ACCEPTANCE_INTEGRATION") == "1", "requires disposable Redis and PostgreSQL")
class CollectionIntegration(unittest.TestCase):
    def setUp(self):
        market.metadata.create_all(market.engine)
        with market.engine.begin() as connection:
            connection.execute(market.record_revisions.delete())
            connection.execute(market.quote_history.delete())
            connection.execute(market.market_records.delete())
        market.redis_sync.flushdb()
        tasks._redis.flushdb()
        from redis import Redis
        Redis.from_url(app.conf.broker_url).flushdb()

    def start_api(self, module, **env):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            base = f"http://127.0.0.1:{listener.getsockname()[1]}"
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", module, "--fd", str(listener.fileno()), "--log-level", "warning"],
                pass_fds=(listener.fileno(),), env={**os.environ, **env},
            )
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        for _ in range(100):
            if proc.poll() is not None:
                self.fail(f"{module} failed to start")
            try:
                with urlopen(base + "/health", timeout=.2):
                    return base
            except (URLError, TimeoutError):
                time.sleep(.05)
        self.fail(f"{module} did not become ready")

    def test_overlapping_readers_schedule_and_retry_collect_once(self):
        token = "Bearer " + os.environ["MARKET_INTERNAL_TOKEN"]
        market.metadata.create_all(market.engine)
        with market.engine.connect() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(market.market_records)), 0)
        self.assertEqual(market.redis_sync.dbsize(), 0)
        entered, release = threading.Event(), threading.Event()
        calls = []
        now = datetime.now(ZoneInfo("Asia/Shanghai"))

        async def provider(batch):
            calls.append(batch)
            entered.set()
            self.assertTrue(await asyncio.to_thread(release.wait, 5))
            return {code: {"code": code, "price": 0, "prev_close": 10, "quote_time": now.isoformat(),
                           "trading_date": now.date().isoformat(), "source": "fixture",
                           "currency": "CNY", "price_basis": "raw"} for code in batch}

        def read(code):
            return market.quotes_batch(market.QuotesBatchRequest(codes=[code], scope="portfolio",
                                       universe_codes=["sh600036"]), token)

        async def exercise():
            try:
                first = await read("600036.SH")
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                second = await read("sh600036")
                self.assertEqual(first["items"]["sh600036"]["status"], "missing")
                self.assertTrue(first["refresh_job_id"])
                self.assertEqual(first["refresh_job_id"], second["refresh_job_id"])
                scheduled = await asyncio.to_thread(tasks._collect, "quotes", "stock")
                self.assertEqual(scheduled["count"], 0)
            finally:
                release.set()
            for _ in range(100):
                record = await market.stored("stock", "sh600036")
                if record:
                    break
                await asyncio.sleep(.05)
            self.assertIsNotNone(record)
            retry = await asyncio.to_thread(tasks.refresh.run, "quotes", ["sh600036"])
            self.assertEqual(retry["count"], 0)
            item = (await read("600036"))["items"]["sh600036"]
            self.assertEqual(item["quote"]["price"], 0)
            self.assertEqual(item["quote"]["record_id"], record["record_id"])
            await market.redis.delete(f"tzagent:market:record:{record['record_id']}")
            self.assertEqual(await market.stored("stock", "sh600036"), record)
            await market.redis.aclose()

        with patch("services.market._fetch_stock_batch", side_effect=provider), start_worker(app, pool="solo", perform_ping_check=False):
            asyncio.run(exercise())
        self.assertEqual(calls, [("sh600036",)])

    def test_trade_and_account_reads_complete_during_supplier_timeout(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        market_url = self.start_api("market_service.main:app")
        core_url = self.start_api("main:app", DATABASE_URL=f"sqlite:///{directory}/ledger.db",
                                  MARKET_SERVICE_URL=market_url, MARKET_READ_MODE="service")
        def call(path, data=None, method=None):
            req = Request(core_url + path, data=json.dumps(data).encode() if data is not None else None,
                          method=method, headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=3) as response:
                return json.load(response)

        trade = {"type": "stock", "code": "600000", "price": "10", "shares": "1",
                 "action": "buy", "date": "2026-12-01", "sync_portfolio": True}
        second_account = call("/api/portfolio/accounts", {"name": "acceptance"})["id"]
        for account in (1, second_account):
            call(f"/api/transactions?account_id={account}", trade)
        entered, release = threading.Event(), threading.Event()
        calls = []

        async def timeout(batch):
            calls.append(batch)
            entered.set()
            await asyncio.to_thread(release.wait, 10)
            raise TimeoutError("fixture supplier timeout")

        with patch("services.market._fetch_stock_batch", side_effect=timeout), start_worker(app, pool="solo", perform_ping_check=False):
            try:
                self.assertIsNone(call("/api/portfolio")["summary"]["total_profit"])
                self.assertTrue(entered.wait(4))
                holding, = call(f"/api/portfolio?account_id={second_account}")["holdings"]
                self.assertEqual(holding["market"]["quote_status"], "missing")
                self.assertEqual(len(call("/api/portfolio/accounts")), 2)
                pending = call("/api/transactions", {**trade, "sync_portfolio": False})
                self.assertFalse(call(f"/api/transactions/{pending['id']}", method="DELETE")["portfolio_effect_retained"])
                call("/api/transactions", trade)
            finally:
                release.set()
            for _ in range(100):
                if market.redis_sync.get("tzagent:market:failures:v1:stock:sh600000"):
                    break
                time.sleep(.05)
            self.assertEqual(market.redis_sync.get("tzagent:market:failures:v1:stock:sh600000"), "1")
            self.assertEqual(call("/api/portfolio")["holdings"][0]["shares"], 2)
        self.assertEqual(calls, [("sh600000",)])

    def test_core_backend_reads_exact_observation_through_market_api_adapter(self):
        from services.codes import normalize_stock_code

        directory = self.enterContext(tempfile.TemporaryDirectory())
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        quote = market.standardize("stock", "sh600036", {
            "code": "600036.SH", "price": "12.345678901234", "prev_close": "10.00000001",
            "currency": "CNY", "price_basis": "raw", "quote_time": now.isoformat(),
            "trading_date": now.date().isoformat(), "source": "fixture-provider",
        })
        asyncio.run(market.persist("stock", quote))
        market_url = self.start_api("market_service.main:app", MARKET_INTERNAL_TOKEN=os.environ["MARKET_INTERNAL_TOKEN"])
        core_url = self.start_api(
            "main:app", DATABASE_URL=f"sqlite:///{directory}/ledger.db",
            MARKET_SERVICE_URL=market_url, MARKET_READ_MODE="service",
            MARKET_INTERNAL_TOKEN=os.environ["MARKET_INTERNAL_TOKEN"],
        )

        def call(path, data=None, method=None):
            req = Request(core_url + path, data=json.dumps(data).encode() if data is not None else None,
                          method=method, headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=4) as response:
                return json.load(response)

        call("/api/portfolio", {"type": "stock", "code": "600036.SH", "shares": "10",
                                 "cost_price": "10", "buy_date": now.date().isoformat()})
        result = call("/api/portfolio")
        holding, = result["holdings"]
        self.assertEqual(holding["market"]["code"], normalize_stock_code("600036.SH"))
        self.assertEqual(holding["market"]["price_decimal"], "12.345678901234")
        self.assertEqual(holding["valuation_basis"]["market_record_id"], quote["record_id"])
        self.assertEqual(holding["valuation_basis"]["source"], "fixture-provider")
        self.assertEqual(holding["valuation_basis"]["observation_date"], now.date().isoformat())
        self.assertEqual(holding["day_profit"], 23.46)
        self.assertEqual(holding["total_profit"], 23.46)
