"""Contract tests for the existing ledger gateway against internal market v1."""
import os
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

from integrations.http_client import close_http_client
from integrations.market.client import fetch_funds, fetch_stocks


class MarketBatchContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        app = web.Application()

        async def batch(request):
            body = await request.json()
            self.requests.append((request.path, body, request.headers.get("Authorization")))
            items = {}
            for code in body["codes"]:
                if code == "sh600000":
                    continue
                if request.path.endswith("quotes/batch"):
                    items[code] = {"status": "recent", "quote": {
                        "record_id": "quote-record", "source": "fixture", "currency": "CNY",
                        "price_basis": "raw", "quote_status": "recent",
                        "canonical": {"asset": {"market": "sh", "code": "600036", "type": "stock"},
                                      "quote": {"price": "12.345678901234", "prev_close": "10.00000001",
                                                "currency": "CNY", "price_basis": "raw"},
                                      "dates": {"quote_time": "2026-12-01T10:00:00+08:00",
                                                "trading_date": "2026-12-01", "collected_at": "2026-12-01T02:00:00+00:00"},
                                      "source": "fixture"},
                        "integrity": {"complete": True, "missing_fields": []},
                    }}
                else:
                    items[code] = {"status": "available", "nav": {
                        "record_id": "nav-record", "data_type": "official_nav",
                        "canonical": {"asset": {"market": "fund", "code": code, "type": "fund"},
                                      "nav": {"unit_nav": "1.234567890123", "previous_nav": "1.2",
                                              "data_type": "official_nav"},
                                      "dates": {"nav_date": "2026-11-30", "previous_nav_date": "2026-11-27"},
                                      "source": "fixture"},
                        "integrity": {"complete": True, "missing_fields": []},
                    }}
            return web.json_response({"contract_version": "1", "items": items})

        app.router.add_post("/internal/v1/quotes/batch", batch)
        app.router.add_post("/internal/v1/fund-navs/batch", batch)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.env = patch.dict(os.environ, {"MARKET_SERVICE_URL": self.base, "MARKET_INTERNAL_TOKEN": "fixture",
                                           "MARKET_READ_MODE": "service"})
        self.env.start()
        self.addCleanup(self.env.stop)

    async def asyncTearDown(self):
        await close_http_client()
        await self.runner.cleanup()

    async def test_stock_alias_batch_and_exact_prices_reach_service(self):
        with patch("integrations.market.stocks.fetch_stocks", new_callable=AsyncMock) as legacy:
            result = await fetch_stocks(["600036.SH", "sh600036"])
        self.assertEqual(len(self.requests), 1)
        path, request, authorization = self.requests[0]
        self.assertEqual(path, "/internal/v1/quotes/batch")
        self.assertEqual(request["codes"], ["sh600036"])
        self.assertEqual(authorization, "Bearer fixture")
        self.assertEqual(result["sh600036"]["price_decimal"], "12.345678901234")
        self.assertEqual(result["sh600036"]["prev_close_decimal"], "10.00000001")
        self.assertEqual(result["sh600036"]["quote_time"], "20261201100000")
        self.assertEqual(result["sh600036"]["record_id"], "quote-record")
        legacy.assert_not_awaited()

    async def test_missing_batch_row_remains_explicit_and_is_not_legacy_filled(self):
        with patch("integrations.market.stocks.fetch_stocks", new_callable=AsyncMock) as legacy:
            result = await fetch_stocks(["600000"])
        self.assertEqual(result["sh600000"]["quote_status"], "missing")
        self.assertEqual(self.requests[0][1]["codes"], ["sh600000"])
        legacy.assert_not_awaited()

    async def test_fund_nav_date_and_exact_value_are_mapped_to_existing_shape(self):
        with patch("integrations.market.funds.fetch_funds", new_callable=AsyncMock) as legacy:
            result = await fetch_funds(["000001.OF"])
        self.assertEqual(self.requests[0][0], "/internal/v1/fund-navs/batch")
        self.assertEqual(result["000001"]["nav_date"], "2026-11-30")
        self.assertEqual(result["000001"]["previous_nav_date"], "2026-11-27")
        self.assertEqual(result["000001"]["nav_decimal"], "1.234567890123")
        self.assertEqual(result["000001"]["data_type"], "official_nav")
        legacy.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
