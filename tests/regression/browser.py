"""Real Chromium against the production frontend, with deterministic API responses."""
import json
import os
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get("REG_BROWSER_URL", "http://127.0.0.1:3000")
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
        launch_kwargs = {"args": ["--no-sandbox"]}
        chrome_path = os.environ.get("PLAYWRIGHT_CHROME_PATH", "").strip()
        if chrome_path:
            launch_kwargs["executable_path"] = chrome_path
        cls.browser = cls.playwright.chromium.launch(**launch_kwargs)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 1050})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.errors, self.requests, self.unexpected = [], [], []
        self.authenticated = True
        self.conversations = {}
        self.knowledge_documents = {}
        self.mcp_enabled = False
        self.workspace_guest = False
        self.missing_valuation = False
        self.empty_portfolio = False
        self.fund_period_fixture = False
        self.fund_period_saved = False
        self.two_funds_fixture = False
        self.second_fund_saved = False
        self.trade_keys = []
        self.trade_payloads = []
        self.sync_keys = []
        self.trade_rejection = False
        self.fail_trade_once = False
        self.fail_sync_once = False
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.context.route("**/*", self.handle)
        self.addCleanup(self.check_console)

    def check_console(self):
        self.assertEqual(self.errors, [], "Unhandled browser exception")
        self.assertEqual(self.unexpected, [], "Unmocked API request")

    def handle(self, route):
        request = route.request
        if urlsplit(request.url).netloc != urlsplit(BASE).netloc:
            return route.abort()
        path = urlsplit(request.url).path
        if path in ("/login/register/code", "/login/reset/code", "/login/reset") and request.method == "POST":
            return route.fulfill(status=204)
        if path in ("/login/register", "/login/account") and request.method == "POST":
            self.workspace_guest = False
            return route.fulfill(status=204)
        if not path.startswith("/api/"):
            return route.continue_()
        method = request.method
        self.requests.append((method, path))
        if path == "/api/access":
            if self.workspace_guest:
                return route.fulfill(status=403)
            return route.fulfill(json={"authenticated": True})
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
            "/api/strategy/algorithms": {"default": "quality", "algorithms": [
                {"id": "quality", "label": "综合评分", "description": "综合估值与动量"},
                {"id": "value", "label": "估值优先", "description": "按估值排序"},
            ]},
            "/api/strategy/daily": {"date": "2025-01-01", "source": "eastmoney", "recommendations": [STOCK]},
            "/api/strategy/screen": {"total": 1, "source": "eastmoney", "stocks": [STOCK]},
            "/api/strategy/presets": [],
            "/api/transactions": [{**STOCK, "date": "2025-01-01", "amount": 1000, "action": "buy", "sync_portfolio": False}],
            "/api/transactions/1/sync": {"ok": True},
            "/api/assistant/status": {"authenticated": self.authenticated, "session_configured": True,
                                      "model_configured": True, "mcp_enabled": self.mcp_enabled},
            "/api/mcp/token": {"token": "mcp-browser-fixture", "expires_at": 2000000000},
        }
        if self.empty_portfolio and path == "/api/portfolio" and method == "GET":
            return route.fulfill(json={"holdings": [], "summary": {}})
        if self.two_funds_fixture and path == "/api/portfolio" and method == "GET":
            second_profit = 20 if self.second_fund_saved else None
            return route.fulfill(json={
                "holdings": [
                    {
                        "id": 2, "code": "000001", "name": "移动端验收基金甲", "type": "fund", "market": {},
                        "holding_amount": 110, "valuation_status": "available", "quote_status": "available",
                        "quote_source": "eastmoney", "current_value": 110, "total_profit": 10,
                        "fund_nav_date": "2026-11-26", "fund_previous_nav_date": "2026-11-25",
                        "day_profit": 10,
                    },
                    {
                        "id": 3, "code": "000002",
                        "name": "超长基金名称验收全球均衡配置人民币交易型开放式指数证券投资基金联接基金",
                        "type": "fund", "market": {},
                        "holding_amount": 220, "valuation_status": "available", "quote_status": "available",
                        "quote_source": "eastmoney", "current_value": 220, "total_profit": 35,
                        "fund_nav_date": "2026-11-25", "fund_previous_nav_date": "2026-11-24",
                        "day_profit": second_profit,
                    },
                ],
                "summary": {
                    "total_assets": 330, "total_cost": 300, "total_profit": 30, "fund_assets": 330,
                    "today_profit": None, "fund_daily_missing_count": 0 if self.second_fund_saved else 1,
                    "fund_daily_by_date": [
                        {"nav_date": "2026-11-26", "profit": 10, "missing_count": 1, "incomplete": True},
                        {"nav_date": "2026-11-25", "profit": second_profit, "missing_count": 1, "incomplete": True},
                    ],
                },
            })
        if self.two_funds_fixture and path == "/api/portfolio/3/fund-period" and method == "PUT":
            self.second_fund_saved = True
            return route.fulfill(json={"ok": True})
        if self.fund_period_fixture and path == "/api/portfolio" and method == "GET":
            profit = 10 if self.fund_period_saved else None
            return route.fulfill(json={
                "holdings": [{"id": 2, "code": "110011", "name": "回归基金", "type": "fund", "market": {},
                              "valuation_status": "available", "quote_status": "available",
                              "current_value": 110, "fund_nav_date": "2026-11-26", "fund_previous_nav_date": "2026-11-25",
                              "day_profit": profit}],
                "summary": {"total_assets": 110, "today_profit": None, "fund_daily_missing_count": 1,
                            "fund_daily_by_date": [{"nav_date": "2026-11-26", "profit": profit,
                                                   "missing_count": 1, "incomplete": True}]},
            })
        if self.fund_period_fixture and path == "/api/portfolio/2/fund-period" and method == "PUT":
            self.fund_period_saved = True
            return route.fulfill(json={"ok": True})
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
            if self.trade_rejection:
                return route.fulfill(status=422, json={"detail": "请核对成交股数"})
            return route.fulfill(json={**STOCK, **request.post_data_json, "sync_portfolio": True})
        if path == "/api/transactions/1/sync" and method == "POST":
            self.sync_keys.append(request.headers.get("idempotency-key"))
            if self.fail_sync_once and len(self.sync_keys) == 1:
                return route.abort()
        if path == "/api/assistant/session":
            self.authenticated = True
            return route.fulfill(status=204)
        if path == "/api/assistant/documents":
            if method == "POST":
                record = {"id": "fixture-document", **request.post_data_json}
                self.knowledge_documents[record["id"]] = record
                return route.fulfill(status=201, json=record)
            return route.fulfill(json=list(self.knowledge_documents.values()))
        if path == "/api/assistant/conversations":
            return route.fulfill(json=[
                {"id": key, "title": turns[0]["question"], "updated_at": "2026-01-02T00:00:00"}
                for key, turns in self.conversations.items()
            ])
        if path.startswith("/api/assistant/conversations/"):
            turns = self.conversations.get(path.rsplit("/", 1)[-1])
            return route.fulfill(json=turns) if turns else route.fulfill(status=404)
        if path == "/api/assistant/query":
            request_data = request.post_data_json
            turns = self.conversations.setdefault(request_data["conversation_id"], [])
            result = {"rows": [{**STOCK, "value": 1000}], "operation": "top_weights",
                      "message": "回归持仓结果", "turn_id": len(turns) + 1}
            if request_data.get("mode") == "knowledge":
                result = {"message": "每月复核一次。 [1]", "turn_id": len(turns) + 1, "rows": [], "citations": [{
                    "id": 1, "document_id": "fixture-document", "title": "复核规则",
                    "filename": "复核规则.md", "heading": "频率", "start_line": 2, "end_line": 2,
                    "excerpt": "策略文件需要每月复核一次。", "quote": "每月复核一次。",
                }]}
            turns.append({"id": result["turn_id"], "question": request_data["question"], "result": result})
            return route.fulfill(content_type="text/event-stream",
                                 body=f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\nevent: done\ndata: {{}}\n\n")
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
        self.visit("/portfolio", "持仓总览")
        nav = self.page.get_by_role("navigation")
        expect(nav.get_by_role("link")).to_have_count(5)
        self.page.get_by_role("button", name="收起侧边栏").click()
        expect(nav.get_by_role("link", name="AI小助手")).to_be_visible()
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
        expect(nav.get_by_role("link", name="AI小助手").get_by_text("AI小助手", exact=True)).to_be_visible()

    def test_ui15_guest_can_open_assistant_menu_without_private_requests(self):
        self.workspace_guest = True
        self.visit("/portfolio-assistant", "AI小助手")
        nav = self.page.get_by_role("navigation")
        nav.get_by_role("link", name="AI小助手").click()
        expect(self.page.get_by_role("heading", name="AI小助手")).to_be_visible()
        self.page.get_by_role("link", name="前往登录").click()
        expect(self.page.get_by_role("heading", name=re.compile("让投资账本"))).to_be_visible()
        self.assertIn("next=%2Fportfolio-assistant", self.page.url)
        expect(self.page.get_by_role("dialog", name="登录个人工作台")).to_be_visible()
        self.assertTrue(self.requests)
        self.assertTrue(all(request == ("GET", "/api/access") for request in self.requests))
        dialog = self.page.get_by_role("dialog", name="登录个人工作台")
        dialog.get_by_label("邮箱或用户名").fill("existing@example.com")
        dialog.get_by_label("密码", exact=True).fill("fixture-password")
        with self.page.expect_request("**/login/account") as login_request:
            dialog.get_by_role("button", name=re.compile(r"^登\s*录$")).click()
        self.assertEqual(login_request.value.post_data_json["email"], "existing@example.com")
        expect(self.page).to_have_url(BASE + "/portfolio-assistant")
        expect(self.page.get_by_role("button", name="退出登录")).to_be_visible()

    def test_ui16_registration_confirms_password_before_entering_workspace(self):
        self.workspace_guest = True
        self.page.goto(BASE + "/", wait_until="domcontentloaded")
        expect(self.page.get_by_role("heading", name=re.compile("让投资账本"))).to_be_visible()
        self.page.get_by_role("link", name="注册账号").click()
        dialog = self.page.get_by_role("dialog", name="注册个人工作台")
        dialog.get_by_label("邮箱", exact=True).fill("new@example.com")
        with self.page.expect_request("**/login/register/code") as code_request:
            dialog.get_by_role("button", name="发送验证码").click()
        self.assertEqual(code_request.value.post_data_json, {"email": "new@example.com"})
        expect(dialog.get_by_role("button", name=re.compile("秒后可重发"))).to_be_disabled()
        dialog.get_by_label("邮箱验证码").fill("012345")
        dialog.get_by_label("密码", exact=True).fill("eight-8!")
        dialog.get_by_label("确认密码").fill("different-password")
        submit = dialog.get_by_role("button", name=re.compile(r"^注\s*册$"))
        submit.click()
        expect(dialog.get_by_text("两次输入的密码不一致。")).to_be_visible()
        dialog.get_by_label("确认密码").fill("eight-8!")
        with self.page.expect_request("**/login/register") as request:
            submit.click()
        self.assertEqual(request.value.post_data_json, {
            "email": "new@example.com", "code": "012345", "password": "eight-8!",
        })
        expect(self.page.get_by_role("button", name="退出登录")).to_be_visible()

    def test_password_reset_returns_to_login(self):
        self.workspace_guest = True
        self.page.goto(BASE + "/?action=login", wait_until="domcontentloaded")
        self.page.get_by_role("button", name="忘记密码").click()
        dialog = self.page.get_by_role("dialog", name="重置密码")
        dialog.get_by_label("邮箱", exact=True).fill("existing@example.com")
        with self.page.expect_request("**/login/reset/code"):
            dialog.get_by_role("button", name="发送验证码").click()
        dialog.get_by_label("邮箱验证码").fill("012345")
        dialog.get_by_label("新密码", exact=True).fill("Ab3./qw12345")
        dialog.get_by_label("确认密码").fill("Ab3./qw12345")
        with self.page.expect_request("**/login/reset") as request:
            dialog.get_by_role("button", name="重置密码").click()
        assert request.value.post_data_json["code"] == "012345"
        login = self.page.get_by_role("dialog", name="登录个人工作台")
        expect(login.get_by_text("密码已重置，请使用新密码登录。")).to_be_visible()
        expect(login.get_by_label("密码", exact=True)).to_have_value("")

    def test_ui18_mobile_cover_opens_the_workspace_for_an_existing_session(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.page.goto(BASE + "/", wait_until="domcontentloaded")
        expect(self.page.get_by_role("heading", name=re.compile("让投资账本"))).to_be_visible()
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)
        self.page.get_by_role("link", name="进入工作台").click()
        expect(self.page.get_by_role("heading", name="持仓总览", exact=True)).to_be_visible()

    def test_ui19_cover_is_styled_without_javascript(self):
        with self.browser.new_context(java_script_enabled=False, viewport={"width": 390, "height": 844}) as context:
            page = context.new_page()
            page.goto(BASE + "/", wait_until="domcontentloaded")
            expect(page).to_have_title("智仓工作台")
            expect(page.get_by_role("link", name="智仓首页")).to_have_text("α 智仓")
            title = page.get_by_role("heading", name=re.compile("让投资账本"))
            expect(title).to_be_visible()
            expect(title).to_have_css("color", "rgb(20, 35, 66)")
            expect(page.get_by_role("link", name="登录工作台")).to_be_visible()
            expect(page.get_by_role("navigation", name="首页导航").get_by_role("link", name="登录")).to_have_count(0)
            expect(page.get_by_role("link", name="注册账号")).to_be_visible()
            expect(page.get_by_role("link", name="进入工作台")).not_to_be_visible()
            page.goto(BASE + "/portfolio-assistant", wait_until="domcontentloaded")
            expect(page).to_have_title("智仓工作台")
            expect(title).to_have_count(0)

    def test_ui20_cover_preview_follows_mouse_and_respects_reduced_motion(self):
        self.page.goto(BASE + "/", wait_until="domcontentloaded")
        hero = self.page.locator(".cover-hero")
        card = hero.locator(".cover-preview-window")
        bounds = hero.bounding_box()
        neutral = card.evaluate("(card) => getComputedStyle(card).transform")
        self.page.mouse.move(bounds["x"] + bounds["width"] * 0.85, bounds["y"] + bounds["height"] * 0.35)
        self.page.wait_for_function(
            "neutral => getComputedStyle(document.querySelector('.cover-preview-window')).transform !== neutral",
            arg=neutral,
        )
        self.page.mouse.move(2, 2)
        expect(card).to_have_css("transform", neutral)
        self.page.emulate_media(reduced_motion="reduce")
        self.page.mouse.move(bounds["x"] + bounds["width"] * 0.85, bounds["y"] + bounds["height"] * 0.35)
        expect(card).to_have_css("transform", "none")

    def test_ui21_cover_features_highlight_individually_on_hover(self):
        self.page.goto(BASE + "/", wait_until="domcontentloaded")
        features = self.page.locator("#features article")
        expect(features).to_have_count(3)
        for feature in features.all():
            heading = feature.get_by_role("heading")
            feature.hover()
            expect(feature).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            expect(heading).to_have_css("color", "rgb(13, 36, 74)")
            expect(heading).to_have_css("transform", "matrix(1, 0, 0, 1, 0, -4)")
            self.page.mouse.move(1, 1)
            expect(heading).to_have_css("transform", "none")
            expect(heading).to_have_css("color", "rgb(29, 51, 84)")

    def test_ui17_mcp_token_available_from_assistant(self):
        self.mcp_enabled = True
        self.visit("/portfolio-assistant", "AI小助手")
        self.page.get_by_role("button", name="MCP 访问").click()
        dialog = self.page.get_by_role("dialog", name="MCP 只读访问")
        with self.page.expect_request(lambda req: req.method == "POST" and req.url.endswith("/api/mcp/token")):
            dialog.get_by_role("button", name="生成令牌").click()
        expect(dialog.get_by_role("textbox", name="MCP 令牌")).to_have_value("mcp-browser-fixture")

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
            self.page.get_by_role("button", name="导出 CSV").click()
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
            self.page.get_by_text("低估蓝筹价值", exact=True).click()
        expect(self.page.get_by_text("回归银行")).to_be_visible()
        self.page.get_by_text("综合评分", exact=True).click()
        with self.page.expect_request(lambda request: "/api/strategy/screen?" in request.url
                                      and "algorithm=value" in request.url) as reranked:
            self.page.locator(".ant-select-item-option-content").get_by_text("估值优先", exact=True).click()
        self.assertEqual(parse_qs(urlsplit(reranked.value.url).query)["pe_max"], ["15"])
        expect(self.page.get_by_text("回归银行")).to_be_visible()

    def test_missing_script_returns_404(self):
        self.assertEqual(self.context.request.get(BASE + "/assets/nonexistent.js").status, 404)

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
        warning = dialog.get_by_text("尚未确认提交结果，请勿重复创建，可原样重试")
        expect(warning).to_be_visible()
        expect(code).not_to_be_visible()
        dialog.get_by_role("button", name="稍后重试").click()
        button.click()
        expect(warning).to_be_visible()
        self.page.reload()
        expect(warning).to_be_visible()
        dialog.get_by_role("button", name="原样重试").click()
        expect(dialog).not_to_be_visible()
        receipt = self.page.get_by_role("dialog", name="交易已入账")
        expect(receipt.get_by_text("流水编号 #1", exact=False)).to_be_visible()
        self.assertEqual(len(self.trade_keys), 2)
        self.assertIsNotNone(self.trade_keys[0])
        self.assertEqual(self.trade_keys[0], self.trade_keys[1])
        self.assertEqual(self.trade_payloads[0], self.trade_payloads[1])

    def test_ui11_rejected_transaction_can_be_corrected(self):
        self.trade_rejection = True
        self.visit("/transactions", "交易流水")
        self.page.get_by_role("button", name="记一笔", exact=False).first.click()
        dialog = self.page.get_by_role("dialog", name="快捷交易 / 建仓入账")
        dialog.get_by_role("combobox").last.fill("600036")
        self.page.locator(".ant-select-dropdown:visible").get_by_text("回归银行", exact=True).click()
        submit = dialog.get_by_role("button", name=re.compile(r"确\s*定"))
        submit.click()
        expect(dialog.get_by_text("请核对成交股数")).to_be_visible()
        shares = dialog.locator('input[id$="shares"]')
        expect(shares).to_be_editable()
        shares.fill("10")
        self.trade_rejection = False
        submit.click()
        expect(self.page.get_by_role("dialog", name="交易已入账")).to_be_visible()
        self.assertNotEqual(*self.trade_keys)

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

        self.page.get_by_role("dialog", name="交易流水已更新").get_by_role(
            "button", name=re.compile(r"确\s*定")).click()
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

    def test_fund_nav_period_entry_and_incomplete_subtotal(self):
        self.fund_period_fixture = True
        self.visit("/portfolio", "持仓总览")
        panel = self.page.get_by_role("region", name="基金净值日收益")
        expect(panel.get_by_text("2026-11-26：暂缺 · 不完整，1 只缺失或净值日期不同")).to_be_visible()
        self.page.get_by_role("button", name="收益依据").click()
        dialog = self.page.get_by_role("dialog", name=re.compile("基金收益依据"))
        dialog.get_by_label("期末金额（元）").fill("110")
        dialog.get_by_role("checkbox").check()
        with self.page.expect_request("**/api/portfolio/2/fund-period") as saved:
            dialog.get_by_role("button", name="保存收益依据").click()
        assert saved.value.post_data_json == {
            "basis": "closing_amount", "amount": 110, "confirmed": True,
            "nav_date": "2026-11-26", "previous_nav_date": "2026-11-25", "flows": [],
        }
        expect(panel.get_by_text("+¥10.00", exact=True)).to_be_visible()
        expect(panel.get_by_text(re.compile("不完整，1 只"))).to_be_visible()

    def test_empty_portfolio_defers_echarts_and_uses_local_fonts(self):
        requested = []
        self.empty_portfolio = True
        self.page.on("request", lambda req: requested.append(req.url))
        self.visit("/portfolio", "持仓总览")
        expect(self.page.get_by_text("开始构建你的专属投研资产组合", exact=True)).to_be_visible()
        self.assertFalse(any("/assets/echarts-" in url for url in requested), requested)
        self.assertFalse(any("fonts.googleapis.com" in url or "fonts.gstatic.com" in url for url in requested), requested)
        # Verify local @font-face declarations exist in loaded stylesheets
        local_fonts = self.page.evaluate("""() => {
            const urls = [];
            for (const sheet of document.styleSheets) {
                let rules;
                try { rules = sheet.cssRules; } catch { continue; }
                for (const rule of rules) {
                    if (rule instanceof CSSFontFaceRule) urls.push(rule.style.getPropertyValue('src'));
                }
            }
            return urls;
        }""")
        self.assertTrue(any("inter-latin" in src and ".woff2" in src for src in local_fonts), local_fonts)
        self.assertTrue(any("jetbrains-mono-latin" in src and ".woff2" in src for src in local_fonts), local_fonts)

    def test_mobile_login_portfolio_and_second_fund_evidence(self):
        for width in (320, 390, 430):
            with self.subTest(width=width):
                self.workspace_guest = True
                self.two_funds_fixture = True
                self.second_fund_saved = False
                with self.browser.new_context(
                    viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True,
                ) as ctx:
                    ctx.route("**/*", self.handle)
                    page = ctx.new_page()
                    page.set_default_timeout(5000)
                    page.goto(BASE + "/?action=login", wait_until="domcontentloaded")
                    login = page.get_by_role("dialog", name="登录个人工作台")
                    login.get_by_label("邮箱或用户名").fill("mobile@example.com")
                    login.get_by_label("密码", exact=True).fill("fixture-password")
                    login.get_by_role("button", name=re.compile(r"^登\s*录$")).tap()
                    expect(page.get_by_role("heading", name="持仓总览", exact=True)).to_be_visible()
                    card = page.get_by_test_id("fund-card-000002")
                    expect(card.get_by_text("¥220.00", exact=True)).to_be_visible()
                    expect(card.get_by_text("2026-11-25", exact=True)).to_be_visible()
                    doc_width = page.evaluate("document.documentElement.scrollWidth")
                    self.assertEqual(doc_width, width, f"Horizontal overflow at {width}px: {doc_width}px")
                    button = card.get_by_role("button", name="收益依据", exact=True)
                    button.tap()
                    dialog = page.get_by_role("dialog", name=re.compile("基金收益依据 · 超长基金名称"))
                    expect(dialog.get_by_text("000002", exact=True)).to_be_visible()
                    expect(dialog.get_by_text("2026-11-24 至 2026-11-25")).to_be_visible()
                    amount = dialog.get_by_label("期末金额（元）")
                    amount.tap()
                    expect(amount).to_have_attribute("inputmode", "decimal")
                    page.set_viewport_size({"width": width, "height": 440})
                    amount.fill("220")
                    dialog.get_by_role("checkbox").check()
                    save = dialog.get_by_role("button", name="保存收益依据")
                    expect(save).to_be_in_viewport()
                    with page.expect_request("**/api/portfolio/3/fund-period") as saved:
                        save.tap()
                    self.assertEqual(saved.value.post_data_json["amount"], 220)
                    expect(dialog).not_to_be_visible()
                    page.set_viewport_size({"width": width, "height": 844})
                    expect(card.get_by_text("+¥20.00", exact=True)).to_be_visible()

    def test_ui06_assistant_sign_in_and_sse(self):
        self.authenticated = False
        self.visit("/portfolio-assistant", "AI小助手")
        self.page.get_by_label("账本所有者访问令牌").fill("synthetic-credential-" * 3)
        self.page.get_by_role("button", name=re.compile(r"^登\s*录$")).click()
        self.page.get_by_role("button", name="我当前占比最高的五个持仓是什么？").click()
        expect(self.page.get_by_text("回归持仓结果")).to_be_visible()
        expect(self.page.get_by_text("100%", exact=True)).to_be_visible()
        self.page.get_by_label("持仓问题").fill("再查一次当前仓位")
        self.page.get_by_role("button", name="发送问题").click()
        log = self.page.get_by_role("log", name="对话消息")
        expect(log.get_by_text("回归持仓结果", exact=True)).to_have_count(2)
        history = self.page.get_by_role("navigation", name="历史会话")
        title = "我当前占比最高的五个持仓是什么？"
        expect(history.get_by_role("button", name=title)).to_be_visible()
        self.page.get_by_role("button", name="新对话").click()
        expect(log.get_by_text("回归持仓结果", exact=True)).to_have_count(0)
        self.page.reload()
        history.get_by_role("button", name=title).click()
        expect(log.get_by_text("回归持仓结果", exact=True)).to_have_count(2)
        self.page.set_viewport_size({"width": 430, "height": 900})
        self.page.reload()
        toggle = self.page.get_by_role("button", name="切换对话历史")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        toggle.click()
        history.get_by_role("button", name=title).click()
        expect(log.get_by_text("回归持仓结果", exact=True)).to_have_count(2)
        expect(toggle).to_have_attribute("aria-expanded", "false")

    def test_assistant_composer_does_not_wait_for_history(self):
        held = []
        self.page.route("**/api/assistant/conversations", lambda route: held.append(route))
        self.visit("/portfolio-assistant", "AI小助手")
        expect(self.page.get_by_text("正在加载历史…")).to_be_visible()
        self.page.get_by_label("持仓问题").fill("查看我的持仓")
        expect(self.page.get_by_role("button", name="发送问题")).to_be_enabled()
        assert len(held) == 1
        held[0].fulfill(json=[])
        expect(self.page.get_by_text("暂无历史对话")).to_be_visible()

    def test_assistant_knowledge_import_and_citations(self):
        requested = []
        self.page.on("request", lambda request: requested.append(request.url))
        self.visit("/portfolio-assistant", "AI小助手")
        self.page.get_by_label("持仓问题").wait_for()
        assert not any("/assets/AssistantKnowledge-" in url for url in requested)
        assert not any(url.endswith("/api/assistant/documents") for url in requested)
        self.page.get_by_role("button", name="资料库").click()
        drawer = self.page.get_by_role("dialog", name="资料库")
        expect(drawer).to_be_visible()
        assert any("/assets/AssistantKnowledge-" in url for url in requested)
        drawer.locator("input[type=file]").set_input_files({
            "name": "复核规则.md", "mimeType": "text/markdown",
            "buffer": "# 频率\n策略文件需要每月复核一次。".encode(),
        })
        expect(drawer.get_by_label("标题")).to_have_value("复核规则")
        drawer.get_by_role("button", name="保存资料").click()
        expect(drawer.get_by_role("button", name="复核规则", exact=True)).to_be_visible()
        self.page.keyboard.press("Escape")
        expect(drawer).to_be_hidden()
        self.page.get_by_text("资料问答", exact=True).click()
        self.page.get_by_label("资料问题").fill("多久复核策略文件？")
        self.page.get_by_role("button", name="发送问题").click()
        expect(self.page.locator(".assistant-answer-text")).to_have_text("每月复核一次。 [1]")
        citation = self.page.get_by_text(re.compile(r"复核规则.*频率.*第 2"))
        citation.click()
        excerpt = self.page.locator(".assistant-citations details p")
        expect(excerpt).to_have_text("策略文件需要每月复核一次。")
        expect(excerpt.locator("mark")).to_have_text("每月复核一次。")

    def test_ui09_theme_persistence_and_auto_refresh(self):
        self.visit("/portfolio", "持仓总览")
        self.page.locator(".app-topbar-actions button").last.click()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        self.page.reload()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        self.page.clock.install()
        switch = self.page.get_by_role("switch", name="每 5 秒刷新行情")
        expect(switch).to_be_checked()
        switch.click()
        switch.click()
        with self.page.expect_request("**/api/market/indices"), self.page.expect_request("**/api/portfolio"):
            self.page.clock.fast_forward(5000)
        switch.click()
        self.page.reload()
        expect(switch).not_to_be_checked()


if __name__ == "__main__":
    unittest.main(verbosity=2)
