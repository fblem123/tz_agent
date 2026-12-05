import asyncio
import os
from uuid import uuid4
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, func, select

from market_service import main as market


class MarketPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.engine = create_engine(f"sqlite:///{Path(self.directory.name) / 'market.db'}")
        if url := os.getenv("TZAGENT_TEST_POSTGRES_URL"):
            schema = "qa_market_" + uuid4().hex
            self.engine = create_engine(url, execution_options={"schema_translate_map": {market.metadata.schema: schema}})
            with self.engine.begin() as conn:
                conn.exec_driver_sql(f"CREATE SCHEMA {schema}")

            def drop_schema():
                with self.engine.begin() as conn:
                    conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
                self.engine.dispose()
            self.addCleanup(drop_schema)
        self.original_engine = market.engine
        market.engine = self.engine
        market.metadata.create_all(self.engine)
        self.redis_set = patch.object(market.redis, "set", new_callable=AsyncMock)
        self.redis_delete = patch.object(market.redis, "delete", new_callable=AsyncMock)
        self.redis_get = patch.object(market.redis, "get", new_callable=AsyncMock, return_value=None)
        self.redis_set.start()
        self.redis_delete.start()
        self.redis_get.start()
        self.addAsyncCleanup(self._cleanup)

    async def _cleanup(self):
        self.redis_set.stop()
        self.redis_delete.stop()
        self.redis_get.stop()
        market.engine = self.original_engine
        self.engine.dispose()
        self.directory.cleanup()

    def stock(self, price, quote_time=None, trading_date=None):
        current = datetime.now(ZoneInfo("Asia/Shanghai"))
        quote_time = quote_time or current.isoformat()
        trading_date = trading_date or current.date().isoformat()
        return market.standardize("stock", "sh600036", {
            "code": "sh600036", "price": str(price), "prev_close": "10.00",
            "quote_time": quote_time, "trading_date": trading_date,
            "currency": "CNY", "price_basis": "raw", "source": "test-provider",
        })

    def fund(self, data_type, nav_date=None, nav="1.25"):
        payload = {
            "code": "000001", "data_type": data_type,
            "source": "test-provider", "previous_nav": "1.20",
            "previous_nav_date": "2026-11-27",
        }
        if data_type == "official_nav":
            payload.update(nav=nav, nav_date=nav_date)
        else:
            payload.update(est_nav=nav, estimate_time=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat())
        return market.standardize("fund", "000001", payload)

    async def test_duplicate_write_keeps_record_identity_and_history_idempotent(self):
        first = self.stock("10.5")
        await market.persist("stock", first)
        stored = await market.stored("stock", "sh600036")
        await market.persist("stock", self.stock("10.5", first["quote_time"], first["trading_date"]))
        stored_after_duplicate = await market.stored("stock", "sh600036")
        with self.engine.connect() as connection:
            history_count = connection.scalar(select(func.count()).select_from(market.quote_history))
        self.assertEqual(stored["record_id"], stored_after_duplicate["record_id"])
        self.assertEqual(history_count, 1)

    async def test_out_of_order_stock_response_cannot_replace_newer_quote(self):
        current = datetime.now(ZoneInfo("Asia/Shanghai"))
        newer = current.isoformat()
        older = (current - timedelta(minutes=1)).isoformat()
        await market.persist("stock", self.stock("12.00", newer, current.date().isoformat()))
        await market.persist("stock", self.stock("11.00", older, current.date().isoformat()))
        stored = await market.stored("stock", "sh600036")
        self.assertEqual(stored["price"], "12.00")

    async def test_official_nav_dates_and_intraday_estimate_remain_separate(self):
        await market.persist("fund", self.fund("official_nav", "2026-11-27", "1.20"))
        await market.persist("fund", self.fund("official_nav", "2026-11-30", "1.25"))
        await market.persist("fund", self.fund("intraday_estimate", nav="1.30"))
        first_date = await market.stored("fund", "000001", "2026-11-27")
        last_date = await market.stored("fund", "000001", "2026-11-30")
        latest = await market.stored("fund", "000001")
        with self.engine.connect() as connection:
            records = connection.execute(select(market.market_records.c.data_type,
                                                market.market_records.c.observation_date)).all()
        self.assertEqual(first_date["nav"], "1.20")
        self.assertEqual(last_date["nav"], "1.25")
        self.assertEqual(latest["nav_date"], "2026-11-30")
        self.assertEqual({tuple(row) for row in records}, {
            ("official_nav", "2026-11-27"),
            ("official_nav", "2026-11-30"),
            ("intraday_estimate", "latest"),
        })

    async def test_missing_stale_and_real_zero_price_have_distinct_states(self):
        missing = market.missing_quote("sh600036")
        old = market.standardize("stock", "sh600036", {
            "code": "sh600036", "price": "0", "prev_close": "10",
            "quote_time": "2020-01-01 10:00:00", "trading_date": "2020-01-01",
            "currency": "CNY", "price_basis": "raw", "source": "test-provider",
        })
        now = datetime.fromisoformat("2026-12-01T10:00:00+08:00")
        zero = self.stock("0", now.isoformat(), "2026-12-01")
        self.assertEqual(missing["quote_status"], "missing")
        self.assertEqual(market.stock_status(old, now), "expired")
        self.assertEqual(market.stock_status(zero, now), "recent")
        self.assertEqual(zero["canonical"]["quote"]["price"], "0")

    async def test_freshness_uses_last_session_through_long_holiday_and_lunch(self):
        close = self.stock("10", "2026-02-13T15:00:00+08:00", "2026-02-13")
        lunch = self.stock("10", "2026-02-24T11:30:00+08:00", "2026-02-24")
        def status(quote, local):
            return market.stock_status(quote, datetime.fromisoformat(local + "+08:00"))
        self.assertEqual(status(close, "2026-02-23T12:00:00"), "recent")
        self.assertEqual(status(close, "2026-02-24T09:29:00"), "recent")
        self.assertEqual(status(close, "2026-02-24T10:00:00"), "expired")
        self.assertEqual(status(lunch, "2026-02-24T12:30:00"), "recent")
        self.assertEqual(status(lunch, "2026-02-24T13:06:00"), "expired")
        self.assertEqual(status(close, "2027-01-05T10:00:00"), "unverified")

    async def test_supplier_zero_and_decimal_precision(self):
        from services.market import _parse_one
        fields = [""] * 35
        fields[2:5] = ["600036", "0", "12.123456789012345678"]
        fields[30] = "20261201100000"
        parsed = _parse_one("sh600036", "~".join(fields))
        observation = market.standardize("stock", "sh600036", parsed)
        self.assertEqual(observation["canonical"]["quote"]["prev_close"], fields[4])
        self.assertEqual(parsed["change_pct"], -100)

    async def test_concurrent_first_writes_retain_newest_quote(self):
        quotes = [self.stock(str(i), f"2026-11-30T10:00:{i:02d}+08:00", "2026-11-30") for i in range(8)]
        await asyncio.gather(*(asyncio.to_thread(asyncio.run, market.persist("stock", q)) for q in reversed(quotes)))
        self.assertEqual((await market.stored("stock", "sh600036"))["price"], "7")

    async def test_late_nav_reply_after_revision_and_absent_requested_date(self):
        initial = self.fund("official_nav", "2026-11-30", "1.20")
        revised = self.fund("official_nav", "2026-11-30", "1.21")
        await market.persist("fund", initial)
        await market.persist("fund", revised)
        await market.persist("fund", initial)
        await market.persist("fund", self.fund("official_nav", "2026-11-27", "1.19"))
        latest = await market.stored("fund", "000001")
        self.assertEqual((latest["nav_date"], latest["nav"]), ("2026-11-30", "1.21"))
        self.assertIsNone(await market.stored("fund", "000001", "2026-11-26"))
        with self.engine.connect() as conn:
            revision = conn.execute(select(market.record_revisions)).mappings().one()
        self.assertEqual(revision["current_payload"]["record_id"], latest["record_id"])
        self.assertEqual(revision["previous_payload"]["nav"], "1.20")

    async def test_universe_collection_deduplicates_codes_across_scopes(self):
        from market_service import tasks

        with patch.object(tasks._redis, "smembers", return_value={"sh600036"}), \
             patch.object(tasks._redis, "exists", return_value=0), \
             patch.object(tasks, "_run_refresh_with_asset_locks", return_value={"status": "complete", "count": 1}) as collect:
            result = tasks._collect("quotes", "stock")
        self.assertEqual(result["count"], 1)
        collect.assert_called_once_with("quotes", ["sh600036"], None)

    async def test_fund_batch_distinguishes_latest_unverified_from_dated_available(self):
        from market_service.main import FundNavsBatchRequest, fund_navs_batch

        record = self.fund("official_nav", "2026-11-30", "1.25")
        record["record_id"] = "nav-record"
        with patch.dict(os.environ, {"MARKET_INTERNAL_TOKEN": "test-token"}), \
             patch("market_service.main.stored", new_callable=AsyncMock, return_value=record), \
             patch("market_service.main.submit_refresh", new_callable=AsyncMock, return_value=None):
            latest = await fund_navs_batch(
                FundNavsBatchRequest(codes=["000001"]), "Bearer test-token")
            dated = await fund_navs_batch(
                FundNavsBatchRequest(codes=["000001"], nav_date="2026-11-30"), "Bearer test-token")

        self.assertEqual(latest["items"]["000001"]["status"], "unverified")
        self.assertEqual(latest["items"]["000001"]["nav"]["quote_status"], "unverified")
        self.assertEqual(dated["items"]["000001"]["status"], "available")
        self.assertEqual(dated["items"]["000001"]["nav"]["quote_status"], "available")

    async def test_internal_batch_rejects_invalid_bearer_token(self):
        from fastapi import HTTPException
        from market_service.main import QuotesBatchRequest, quotes_batch

        with patch.dict(os.environ, {"MARKET_INTERNAL_TOKEN": "test-token"}):
            with self.assertRaises(HTTPException) as caught:
                await quotes_batch(QuotesBatchRequest(codes=[]), "Bearer wrong")
        self.assertEqual(caught.exception.status_code, 401)

    async def test_equal_timestamp_distinct_payload_does_not_overwrite_revision(self):
        first = self.fund("official_nav", "2026-11-30", "1.21")
        tied = self.fund("official_nav", "2026-11-30", "1.20")
        tied["collected_at"] = first["collected_at"]
        tied["canonical"]["dates"]["collected_at"] = first["collected_at"]
        await market.persist("fund", first)
        await market.persist("fund", tied)
        stored = await market.stored("fund", "000001", "2026-11-30")
        self.assertEqual(stored["nav"], "1.21")

    async def test_collector_fund_history_handles_placeholder_dashes(self):
        from services import fund as collector_fund

        class FakeResponse:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def text(self, **_kwargs):
                return 'jQuery({"Data":{"LSJZList":[{"FSRQ":"2026-12-01","DWJZ":"1.2500","LJJZ":"--","JZZZL":"--"}]}})'

        class FakeSession:
            def get(self, *_args, **_kwargs):
                return FakeResponse()

        collector_fund._history_cache._store.clear()
        with patch.object(collector_fund, "get_http_session", AsyncMock(return_value=FakeSession())), \
             patch.object(collector_fund, "read_market_cache", AsyncMock(return_value=None)), \
             patch.object(collector_fund, "write_market_cache", AsyncMock()):
            rows = await collector_fund.fetch_fund_history("000001", 2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["nav"], 1.25)
        self.assertIsNone(rows[0]["acc_nav"])
        self.assertIsNone(rows[0]["change_pct"])


if __name__ == "__main__":
    unittest.main()
