"""Real Chromium against the production frontend, with deterministic API responses."""
import json
import os
import re
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("REG_BROWSER_URL", "http://127.0.0.1:3000")
DOC = "11111111-1111-4111-8111-111111111111"
RUN = "22222222-2222-4222-8222-222222222222"
NOW = "2025-01-01T03:00:00Z"
STOCK = {"id": 1, "type": "stock", "code": "sh600036", "name": "回归银行", "price": 10,
         "shares": 100, "cost_price": 9, "current_value": 1000, "weight_pct": 100, "total_profit": 100,
         "market": {"price": 10, "prev_close": 9, "low": 8, "high": 11, "change_pct": 2}}
DEMO = {"holdings": [STOCK], "summary": {"total_assets": 1000, "total_cost": 900, "total_profit": 100,
                                          "stock_assets": 1000}}
BARS = [{"date": f"2025-01-{day:02d}", "open": 9, "close": 10, "low": 8, "high": 11, "volume": 100}
        for day in range(1, 21)]


class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(args=["--no-sandbox"])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 1050})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.requests, self.unexpected = [], [], []
        self.authenticated = True
        self.missing_valuation = False
        self.trade_keys = []
        self.trade_payloads = []
        self.sync_keys = []
        self.fail_trade_once = False
        self.fail_sync_once = False
        self.report_status = "queued"
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.context.route("**/*", self.handle)
        self.addCleanup(self.check_console)

    def check_console(self):
        self.assertEqual(self.errors, [], "Unhandled browser exception")
        self.assertEqual(self.unexpected, [], "Unmocked API request")

    def run_data(self):
        return {"id": RUN, "status": self.report_status,
                "scope": {"topic": "回归主题", "mode": "portfolio", "asset_type": "all", "document_ids": []},
                "created_at": NOW, "step_no": 7 if self.report_status == "succeeded" else 0, "steps": {},
                "error": None, "reserved": 10, "budget": {"total": 30},
                "report": {"metrics": [{"id": "positions", "label": "持仓数量", "value": 1, "unit": "只"}],
                           "highlights": [], "sections": {}, "citations": [], "research_note": None,
                           "workflow_version": "test", "model": {"name": "fixture", "revision": "1"},
                           "data_cutoff": {"portfolio": NOW, "research_retrieved_at": None}, "sources": []}
                          if self.report_status == "succeeded" else None}

    def handle(self, route):
        request = route.request
        if urlsplit(request.url).netloc != urlsplit(BASE).netloc:
            return route.abort()
        path = urlsplit(request.url).path
        if not path.startswith("/api/"):
            return route.continue_()
        method = request.method
        self.requests.append((method, path))
        values = {
            "/api/market/indices": [{**STOCK, "code": "sh000001", "name": "回归指数"}],
            "/api/portfolio": DEMO,
            "/api/portfolio/demo": {"added": 6},
            "/api/portfolio/import": {"imported": 1, "updated": 0},
            "/api/market/stock/sh600036": STOCK,
            "/api/market/stock/600036": STOCK,
            "/api/watchlist": [STOCK],
            "/api/watchlist/search": [STOCK],
            "/api/watchlist/stock/sh600036/analysis": {**STOCK, "kline": BARS, "score": 75, "position": 70},
            "/api/strategy/daily": {"date": "2025-01-01", "source": "eastmoney", "recommendations": [STOCK]},
            "/api/strategy/screen": {"total": 1, "source": "eastmoney", "stocks": [STOCK]},
            "/api/strategy/presets": [],
            "/api/transactions": [{**STOCK, "date": "2025-01-01", "amount": 1000, "action": "buy", "sync_portfolio": False}],
            "/api/transactions/1/sync": {"ok": True},
            "/api/assistant/status": {"authenticated": self.authenticated, "session_configured": True, "model_configured": True},
            "/api/assistant/research/ask": {"answer": "库存上升。", "citations": [
                {"document_id": DOC, "filename": "回归研报.pdf", "version": "a" * 64, "section": "风险",
                 "page": 2, "line_start": 2, "line_end": 2, "quote": "库存上升。"}]},
            "/api/assistant/reports": {"enabled": True, "runs": []},
            f"/api/assistant/reports/{RUN}": self.run_data(),
        }
        if path == "/api/portfolio" and method == "GET" and self.missing_valuation:
            if self.missing_valuation == "partial":
                return route.fulfill(json={
                    "holdings": [STOCK, {"id": 2, "code": "110011", "name": "回归基金", "type": "fund",
                                        "valuation_status": "missing", "current_value": None}],
                    "summary": {**DEMO["summary"], "fund_assets": None, "unvalued_count": 1,
                                "valuation_status": "partial"},
                })
            return route.fulfill(json={
                "holdings": [{**STOCK, "current_value": None, "total_profit": None, "weight_pct": None,
                              "valuation_status": "missing", "market": {}}],
                "summary": {"total_assets": None, "total_profit": None, "today_profit": None,
                            "total_cost": 900, "unvalued_count": 1, "unvalued_profit_count": 1,
                            "unvalued_today_count": 1, "valuation_status": "missing"},
            })
        if path == "/api/transactions/1" and method == "PUT":
            return route.fulfill(json={**STOCK, **request.post_data_json, "sync_portfolio": False})
        if path == "/api/transactions/import" and method == "POST":
            return route.fulfill(json={"transactions": request.post_data_json["transactions"]})
        if path == "/api/transactions" and method == "POST":
            self.trade_keys.append(request.headers.get("idempotency-key"))
            self.trade_payloads.append(request.post_data_json)
            if self.fail_trade_once and len(self.trade_keys) == 1:
                return route.abort()
            return route.fulfill(json={**STOCK, "sync_portfolio": True})
        if path == "/api/transactions/1/sync" and method == "POST":
            self.sync_keys.append(request.headers.get("idempotency-key"))
            if self.fail_sync_once and len(self.sync_keys) == 1:
                return route.abort()
        research = "/api/assistant/research/documents"
        if path == research:
            if method == "POST":
                return route.fulfill(status=202, json={"id": DOC, "status": "queued", "duplicate": False})
            return route.fulfill(json={"documents": [{"id": DOC, "filename": "回归研报.pdf", "kind": "pdf",
                                                      "status": "ready", "page_count": 2, "text_page_count": 2}],
                                       "index_ready": True, "embedding_configured": True, "answer_configured": True})
        if path == f"{research}/{DOC}/source":
            self.assertIn("page=2", request.url)
            return route.fulfill(content_type="text/plain; charset=utf-8", body="风险\n库存上升。")
        if path == research + "/" + DOC and method == "DELETE":
            return route.fulfill(status=202)
        if path == "/api/assistant/session":
            self.authenticated = True
            return route.fulfill(status=204)
        if path == "/api/assistant/query":
            result = {"rows": [{**STOCK, "value": 1000}], "operation": "top_weights", "message": "回归持仓结果"}
            return route.fulfill(content_type="text/event-stream",
                                 body=f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\nevent: done\ndata: {{}}\n\n")
        if path == "/api/assistant/reports" and method == "POST":
            return route.fulfill(status=202, json=self.run_data())
        if path == f"/api/assistant/reports/{RUN}/events":
            self.report_status = "succeeded"
            return route.fulfill(content_type="text/event-stream", body="event: done\ndata: {}\n\n")
        if path == "/api/portfolio/export/csv":
            return route.continue_()
        if path in values:
            return route.fulfill(json=values[path])
        self.unexpected.append((method, path))
        return route.fulfill(status=404, json={"detail": "unknown fixture route"})

    def visit(self, path, heading):
        self.page.goto(BASE + path, wait_until="domcontentloaded")
        expect(self.page.get_by_role("heading", name=heading, exact=True)).to_be_visible()

    def test_ui01_sidebar_navigation_desktop_mobile_and_refresh(self):
        self.visit("/", "持仓总览")
        nav = self.page.get_by_role("navigation")
        expect(nav.get_by_role("link")).to_have_count(7)
        self.page.get_by_role("button", name="收起侧边栏").click()
        expect(nav.get_by_role("link", name="研报问答")).to_be_visible()
        nav.get_by_role("link", name="自选观察").click()
        expect(self.page).to_have_url(BASE + "/watchlist")
        expect(nav.get_by_role("link", name="自选观察")).to_have_attribute("aria-current", "page")
        self.page.go_back()
        expect(self.page.get_by_role("heading", name="持仓总览")).to_be_visible()
        with self.page.expect_request("**/api/market/indices"):
            self.page.get_by_role("button", name="刷新行情").click()
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.reload()
        expect(self.page.get_by_role("button", name="展开侧边栏")).to_be_visible()

    def test_ui02_portfolio_chart_privacy_add_import_export(self):
        self.visit("/portfolio", "持仓总览")
        expect(self.page.get_by_text("¥1,000.00", exact=True).first).to_be_visible()
        expect(self.page.locator("canvas").first).to_be_visible()
        self.page.get_by_title("隐藏金额").click()
        expect(self.page.get_by_text("¥ ****", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="新增持仓").click()
        expect(self.page.get_by_role("dialog", name="新增持仓标的")).to_be_visible()
        self.page.get_by_role("button", name=re.compile(r"取\s*消")).click()
        with self.page.expect_request(lambda req: req.method == "POST" and "/portfolio/import" in req.url):
            self.page.locator("input[type=file]").set_input_files(
                {"name": "holdings.csv", "mimeType": "text/csv", "buffer": b"type,code\nstock,600036"})
        with self.page.expect_download() as download:
            self.page.get_by_role("link", name="导出 CSV").click()
        self.assertEqual(download.value.suggested_filename, "holdings.csv")

    def test_ui03_watchlist_filter_and_analysis_drawer(self):
        self.visit("/watchlist", "自选观察")
        expect(self.page.get_by_text("回归银行")).to_be_visible()
        self.page.get_by_placeholder("过滤代码或名称...").fill("does-not-match")
        expect(self.page.get_by_text("回归银行")).to_have_count(0)
        self.page.get_by_placeholder("过滤代码或名称...").clear()
        self.page.get_by_role("button", name="诊断").click()
        expect(self.page.get_by_role("dialog").get_by_text("回归银行")).to_be_visible()
        expect(self.page.get_by_role("dialog").locator("canvas").first).to_be_visible()

    def test_ui04_strategy_daily_and_screen(self):
        self.visit("/strategy", "量化选股")
        expect(self.page.get_by_text("回归银行")).to_be_visible()
        self.page.get_by_text("多因子条件选股器", exact=True).click()
        with self.page.expect_request("**/api/strategy/screen?*"):
            self.page.get_by_text("低估蓝筹红利", exact=True).click()
        expect(self.page.get_by_text("回归银行")).to_be_visible()

    def test_ui05_transactions_sync_and_quick_trade_dialog(self):
        self.visit("/transactions", "交易流水")
        with self.page.expect_request("**/api/transactions/1/sync"):
            self.page.get_by_role("row").filter(has_text="回归银行").get_by_role("button").filter(has_text=re.compile(r"同\s*步")).click()
        self.page.get_by_role("button", name="记一笔", exact=False).first.click()
        expect(self.page.get_by_role("dialog", name="快捷交易 / 建仓入账")).to_be_visible()

    def test_ui10_stock_sell_requires_positive_shares(self):
        self.visit("/transactions", "交易流水")
        self.page.get_by_role("button", name="记一笔", exact=False).first.click()
        dialog = self.page.get_by_role("dialog", name="快捷交易 / 建仓入账")
        dialog.locator(".ant-select").nth(1).click()
        self.page.locator(".ant-select-dropdown:visible").get_by_text("卖出减仓", exact=True).click()
        shares = dialog.locator('input[id$="shares"]')
        expect(shares).to_have_attribute("aria-valuemin", "0.0001")
        shares.fill("")
        dialog.get_by_role("button", name=re.compile(r"确\s*定")).click()
        expect(dialog.get_by_text("卖出股数必须大于 0", exact=True)).to_be_visible()
        self.assertNotIn(("POST", "/api/transactions"), self.requests)

    def test_ui11_transaction_retry_reuses_request_key(self):
        self.fail_trade_once = True
        self.visit("/transactions", "交易流水")
        button = self.page.get_by_role("button", name="记一笔", exact=False).first
        button.click()
        dialog = self.page.get_by_role("dialog", name="快捷交易 / 建仓入账")
        code = dialog.get_by_role("combobox").last
        code.fill("600036")
        self.page.locator(".ant-select-dropdown:visible").get_by_text("回归银行", exact=True).click()
        dialog.locator('input[id$="amount"]').fill("1000")
        submit = dialog.get_by_role("button", name=re.compile(r"确\s*定"))
        submit.click()
        expect(self.page.get_by_text("操作失败", exact=True)).to_be_visible()
        submit.click()
        expect(dialog).not_to_be_visible()
        self.assertEqual(len(self.trade_keys), 2)
        self.assertIsNotNone(self.trade_keys[0])
        self.assertEqual(self.trade_keys[0], self.trade_keys[1])
        self.assertEqual(self.trade_payloads[0], self.trade_payloads[1])

    def test_ui12_manual_sync_retry_reuses_request_key(self):
        self.fail_sync_once = True
        self.visit("/transactions", "交易流水")
        sync = self.page.get_by_role("row").filter(has_text="回归银行").get_by_role("button").filter(
            has_text=re.compile(r"同\s*步"))
        sync.click()
        expect(self.page.get_by_text("同步失败", exact=True)).to_be_visible()
        sync.click()
        expect(self.page.get_by_text("已同步更新至持仓组合", exact=True)).to_be_visible()
        self.assertEqual(len(self.sync_keys), 2)
        self.assertIsNotNone(self.sync_keys[0])
        self.assertEqual(self.sync_keys[0], self.sync_keys[1])

    def test_ui13_edit_dividend_and_import_batch(self):
        self.visit("/transactions", "交易流水")
        self.page.get_by_role("button", name=re.compile(r"编\s*辑")).click()
        dialog = self.page.get_by_role("dialog", name="编辑交易流水")
        dialog.locator(".ant-select").nth(1).click()
        self.page.locator(".ant-select-dropdown:visible").get_by_text("现金分红", exact=True).click()
        expect(dialog.locator('input[id$="shares"]')).not_to_be_visible()
        dialog.locator('input[id$="amount"]').fill("25")
        with self.page.expect_request(lambda req: req.method == "PUT" and req.url.endswith("/api/transactions/1")) as edited:
            dialog.get_by_role("button", name=re.compile(r"确\s*定")).click()
        self.assertEqual(edited.value.post_data_json["action"], "dividend")
        self.assertNotIn("shares", edited.value.post_data_json)
        expect(dialog).not_to_be_visible()

        self.page.get_by_role("button", name="批量导入").click()
        dialog = self.page.get_by_role("dialog", name="批量导入交易")
        payload = [{"type": "fund", "code": "000001", "action": "buy", "amount": 20, "date": "2025-01-02"}]
        dialog.get_by_label("交易 JSON 数组").fill(json.dumps(payload))
        with self.page.expect_request("**/api/transactions/import") as imported:
            dialog.get_by_role("button", name=re.compile(r"^导\s*入$")).click()
        self.assertEqual(imported.value.post_data_json, {"transactions": payload})
        self.assertTrue(imported.value.headers.get("idempotency-key"))
        expect(self.page.get_by_text("已导入 1 笔交易")).to_be_visible()

    def test_ui14_missing_valuation_is_not_displayed_as_zero(self):
        self.missing_valuation = True
        self.visit("/portfolio", "持仓总览")
        expect(self.page.get_by_text("1 项暂缺估值", exact=True)).to_be_visible()
        row = self.page.get_by_role("row").filter(has_text="回归银行")
        expect(row.get_by_text("暂缺估值", exact=True)).to_be_visible()
        expect(row.get_by_text("仓位 —", exact=True)).to_be_visible()
        expect(self.page.get_by_text("¥0.00", exact=True)).to_have_count(0)
        self.missing_valuation = "partial"
        self.page.reload()
        expect(self.page.get_by_text("已估值资产小计", exact=True)).to_be_visible()
        expect(self.page.get_by_text(re.compile(r"基金 —$"))).to_be_visible()
        expect(self.page.get_by_role("row").filter(has_text="回归基金").get_by_text("暂缺估值", exact=True)).to_be_visible()

    def test_ui06_assistant_sign_in_and_sse(self):
        self.authenticated = False
        self.visit("/portfolio-assistant", "AI 持仓助手")
        self.page.get_by_label("账本所有者访问令牌").fill("synthetic-credential-" * 3)
        self.page.get_by_role("button", name=re.compile(r"登\s*录")).click()
        self.page.get_by_role("button", name="我当前占比最高的五个持仓是什么？").click()
        expect(self.page.get_by_text("回归持仓结果")).to_be_visible()
        expect(self.page.get_by_text("100%", exact=True)).to_be_visible()

    def test_ui07_research_upload_question_citation_delete(self):
        self.visit("/research", "研报问答")
        with self.page.expect_request(lambda req: req.method == "POST" and "/research/documents?" in req.url):
            self.page.locator("input[type=file]").set_input_files(
                {"name": "test.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.7 synthetic"})
        expect(self.page.get_by_text("PDF 已接收，等待后台解析。")).to_be_visible()
        self.page.get_by_role("combobox", name="研报范围").click()
        self.page.locator(".ant-select-dropdown:visible").get_by_text("回归研报.pdf", exact=True).click()
        self.page.get_by_role("combobox", name="研报范围").press("Escape")
        self.page.get_by_label("研报问题").fill("什么风险？")
        self.page.get_by_role("button", name=re.compile(r"提\s*问")).click()
        expect(self.page.get_by_text("库存上升。", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="回归研报.pdf · 第 2 页 · 第 2 行 · 风险").click()
        expect(self.page.get_by_role("dialog").get_by_text("库存上升。", exact=False)).to_be_visible()
        self.page.get_by_role("dialog").get_by_role("button", name=re.compile(r"Close|关闭")).click()
        self.page.get_by_role("button", name=re.compile(r"^删\s*除$")).click()
        with self.page.expect_request(lambda req: req.method == "DELETE" and req.url.endswith(DOC)):
            self.page.get_by_role("button", name=re.compile(r"确\s*定")).click()

    def test_ui09_theme_persistence_and_auto_refresh(self):
        self.visit("/portfolio", "持仓总览")
        self.page.locator(".app-topbar-actions button").last.click()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        self.page.reload()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        self.page.clock.install()
        self.page.get_by_role("switch", name="每 15 秒刷新行情").click()
        with self.page.expect_request("**/api/market/indices"):
            self.page.clock.fast_forward(15000)

    def test_ui08_report_submission_sse_completion_and_history(self):
        self.visit("/reports", "分析报告")
        self.page.get_by_label("分析主题").fill("回归主题")
        self.page.get_by_role("button", name="生成报告").click()
        expect(self.page.get_by_role("heading", name="已校验报告")).to_be_visible()
        expect(self.page.get_by_text("持仓数量 · 1 只")).to_be_visible()
        expect(self.page.get_by_role("button", name="查看")).to_be_visible()


if __name__ == "__main__":
    unittest.main(verbosity=2)
