"""Browser acceptance against the real private workspace API and PostgreSQL."""
import re
import json
import unittest
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

BASE = "https://web"
PASSWORD = "Test8./x"
SYMBOL = "验收银行"
MARKET_RECORDS = json.loads(Path("/fixture/market-seed.json").read_text(encoding="utf-8"))
SUBMIT = re.compile(r"确\s*定")
SIGN_IN = re.compile(r"^登\s*录$")


class Acceptance(unittest.TestCase):
    def register(self, page, email):
        page.goto(BASE + "/?action=register")
        register = page.get_by_role("dialog", name="注册个人工作台")
        register.get_by_label("邮箱", exact=True).fill(email)
        with page.expect_response("**/login/register/code") as challenge:
            register.get_by_role("button", name="发送验证码").click()
        self.assertEqual(challenge.value.status, 204)
        register.get_by_label("邮箱验证码").fill(Path("/fixture", email + ".code").read_text())
        register.get_by_label("密码", exact=True).fill(PASSWORD)
        register.get_by_label("确认密码").fill(PASSWORD)
        register.get_by_role("button", name=re.compile(r"^注\s*册$")).click()
        expect(page.get_by_role("heading", name="持仓总览", exact=True)).to_be_visible()

    def sign_in(self, page, email):
        page.goto(BASE + "/?action=login")
        login = page.get_by_role("dialog", name="登录个人工作台")
        login.get_by_label("邮箱或用户名").fill(email)
        login.get_by_label("密码", exact=True).fill(PASSWORD)
        login.get_by_role("button", name=SIGN_IN).click()
        expect(page.get_by_role("heading", name="持仓总览", exact=True)).to_be_visible()

    def workflow(self, browser, profile):
        email = f"{profile}@example.org"
        options = {"viewport": {"width": 1440, "height": 900}} if profile == "desktop" else {
            "viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True,
        }
        with browser.new_context(ignore_https_errors=True, **options) as context:
            page = context.new_page()
            page.set_default_timeout(10000)

            def account_request(method, path, data=None):
                access = context.request.get(BASE + "/api/access")
                self.assertEqual(access.status, 200)
                headers = {"X-Workspace-Session": access.json()["workspace_session"]}
                if method == "POST" and path == "/api/transactions":
                    headers["Idempotency-Key"] = str(uuid4())
                return context.request.fetch(BASE + path, method=method, headers=headers, data=data)

            def write(method, path, data):
                response = account_request(method, path, data)
                self.assertEqual(response.status, 200, response.text())
                return response.json()

            def holding(code):
                return next(row for row in read("/api/portfolio")["holdings"] if row["code"] == code)

            def read(path):
                response = account_request("GET", path)
                self.assertEqual(response.status, 200)
                return response.json()

            def equity():
                summary = read("/api/portfolio")["summary"]
                self.assertEqual((summary["total_assets"], summary["total_cost"], summary["total_profit"],
                                  summary["today_profit"]), (1200, 1202, -2, -2))
                stock = holding("sh600036")
                self.assertEqual(stock["market"]["record_id"], MARKET_RECORDS["sh600036"])

            def open_trade():
                page.get_by_role("button", name="记一笔", exact=False).first.click()
                return page.get_by_role("dialog", name="快捷交易 / 建仓入账")

            def fill_stock(dialog, shares):
                dialog.get_by_role("combobox").last.fill("600036")
                page.locator(".ant-select-dropdown:visible").get_by_text(SYMBOL, exact=True).click()
                price_input = dialog.locator('input[id$="price"]')
                expect(price_input).to_have_value("12.0000")
                page.wait_for_load_state("networkidle")
                dialog.locator('input[id$="shares"]').fill(str(shares))

            self.register(page, email)
            expect(page.get_by_text("添加股票或公募基金", exact=False)).to_be_visible()
            self.assertEqual(read("/api/portfolio")["holdings"], [])
            print(profile, "registration and empty portfolio PASS", flush=True)

            page.goto(BASE + "/transactions")
            dialog = open_trade()
            fill_stock(dialog, 100)
            dialog.locator('input[id$="fee"]').fill("2")
            submit = dialog.get_by_role("button", name=SUBMIT)
            held = []
            page.route("**/api/transactions", lambda route: held.append(route)
                       if route.request.method == "POST" else route.continue_())
            submit.click()
            expect(dialog.locator(".ant-btn-loading")).to_be_visible()
            self.assertEqual(len(held), 1)
            key = held[0].request.headers["idempotency-key"]
            original = held[0].fetch()
            self.assertEqual(original.status, 200)
            committed = original.json()
            self.assertEqual(committed["price"], 12, committed)
            held[0].abort("timedout")
            warning = dialog.get_by_text("尚未确认提交结果，请勿重复创建，可原样重试")
            expect(warning).to_be_visible()
            page.unroute("**/api/transactions")
            page.reload()
            expect(warning).to_be_visible()
            with (
                page.expect_request(lambda req: req.method == "POST" and req.url.endswith("/api/transactions")) as replay,
                page.expect_response(lambda res: res.request.method == "GET" and res.url.endswith("/api/transactions")),
            ):
                dialog.get_by_role("button", name="原样重试").click()
            self.assertEqual(replay.value.headers["idempotency-key"], key)
            self.assertEqual(replay.value.post_data, held[0].request.post_data)
            receipt = page.get_by_role("dialog", name="交易已入账")
            expect(receipt.get_by_text(f"流水编号 #{committed['id']}", exact=False)).to_be_visible()
            expect(receipt.get_by_text("已同步至持仓组合")).to_be_visible()
            expect(dialog).not_to_be_visible()
            self.assertEqual(read("/api/transactions"), [committed])
            expect(page.get_by_role("row").filter(has_text="已联动")).to_have_count(1)
            self.assertEqual(holding("sh600036")["shares"], 100)
            page.goto(BASE + "/portfolio")
            page.get_by_role("button", name="收益依据").click()
            evidence = page.get_by_role("dialog", name="股票日收益依据")
            evidence.get_by_label("开盘前持有股数").fill("0")
            evidence.get_by_role("checkbox").first.check()
            evidence.get_by_role("button", name="保存收益依据").click()
            expect(evidence).not_to_be_visible()
            equity()
            print(profile, "trade pending, simulated timeout, idempotent retry and amounts PASS", flush=True)

            page.goto(BASE + "/portfolio")
            expect(page.get_by_text(SYMBOL, exact=True)).to_be_visible()
            expect(page.get_by_text("持有累计盈亏", exact=True)).to_be_visible()
            expect(page.get_by_text("-¥2.00", exact=True).first).to_be_visible()

            page.goto(BASE + "/transactions")
            dialog = open_trade()
            fill_stock(dialog, 5)
            dialog.get_by_role("switch").click()
            dialog.get_by_role("button", name=SUBMIT).click()
            expect(dialog).not_to_be_visible()
            page.get_by_role("dialog", name="交易已入账").get_by_role("button", name=SUBMIT).click()
            expect(page.get_by_text("仅记账", exact=True)).to_be_visible()
            row = page.get_by_role("row").filter(has_text="仅记账")
            row.get_by_role("button", name=re.compile(r"编\s*辑")).click()
            edit = page.get_by_role("dialog", name="编辑交易流水")
            edit.locator('input[id$="shares"]').fill("7")
            edit.get_by_role("button", name=SUBMIT).click()
            expect(edit).not_to_be_visible()
            page.get_by_role("dialog", name="交易流水已更新").get_by_role("button", name=SUBMIT).click()
            self.assertEqual(next(t for t in read("/api/transactions") if not t["sync_portfolio"])["shares"], 7)
            row.get_by_role("button").last.click()
            page.locator(".ant-popover:visible").get_by_role("button", name=SUBMIT).click()
            expect(page.get_by_text("交易记录已删除", exact=True)).to_be_visible()
            self.assertEqual(len(read("/api/transactions")), 1)
            equity()

            dialog = open_trade()
            fill_stock(dialog, 100)
            dialog.get_by_role("button", name=SUBMIT).click()
            expect(dialog).not_to_be_visible()
            protected = page.get_by_role("row").filter(has_text="已联动")
            expect(protected).to_have_count(2)
            expect(protected.get_by_role("button", name="撤销交易", exact=True)).to_have_count(2)
            expect(protected.get_by_role("button", name=re.compile(r"编\s*辑|删除"))).to_have_count(0)
            entries = read("/api/transactions")
            second_id = max(row["id"] for row in entries)
            before = holding("sh600036")
            blocked = account_request("DELETE", f"/api/transactions/{second_id}")
            self.assertEqual(blocked.status, 409)
            self.assertEqual(blocked.json()["code"], "SYNCED_TRANSACTION_IMMUTABLE")

            def assert_protected_state():
                self.assertEqual(read("/api/transactions"), entries)
                after = holding("sh600036")
                self.assertEqual((after["shares"], after["cost_price"], after["cost_amount"]),
                                 (200, before["cost_price"], before["cost_amount"]))

            page.reload()
            expect(protected).to_have_count(2)
            assert_protected_state()
            print(profile, "A-01 two synced buys: deletion blocked and ledger unchanged after refresh", flush=True)

            # v28 A-03 reproducer: a prior-day 100-share lot and a 100-share same-day buy at 10.
            # The shared quote is 12 current and 11 previous close.
            today = date.fromisoformat(holding("sh600036")["stock_day_date"])
            for trade_date in (today - timedelta(days=1), today):
                write("POST", "/api/transactions", {
                    "type": "stock", "code": "600000", "name": "历史仓位验收银行",
                    "date": trade_date.isoformat(), "action": "buy", "shares": 100, "price": 10,
                    "sync_portfolio": True,
                })
            self.assertEqual(holding("sh600000")["shares"], 200)
            self.assertIsNone(holding("sh600000")["day_profit"])
            page.goto(BASE + "/portfolio")
            mixed = page.get_by_role("row").filter(has_text="历史仓位验收银行")
            expect(mixed.get_by_text("暂缺", exact=True)).to_be_visible()
            mixed_holding = holding("sh600000")
            write("PUT", f"/api/portfolio/{mixed_holding['id']}/stock-day", {
                "trade_date": today.isoformat(), "opening_shares": 100, "confirmed": True,
            })
            page.reload()
            expect(mixed.get_by_text("+¥300.00", exact=True)).to_be_visible()
            print(profile, "A-03 historical plus same-day holdings confirmed", flush=True)

            # v28 A-02 reproducer: each 110 closing balance belongs to a different NAV date.
            fund_names = {"000001": "验收基金甲", "000002": "验收基金乙"}
            for code, name in fund_names.items():
                write("POST", "/api/portfolio", {
                    "type": "fund", "code": code, "name": name, "holding_amount": 110, "yield_rate": 0,
                })
            page.reload()
            def fund_locator(code):
                if profile == "mobile":
                    return page.get_by_test_id(f"fund-card-{code}")
                return page.locator(f'tr[data-row-key="{holding(code)["id"]}"]')

            for code in fund_names:
                expect(fund_locator(code).get_by_text("暂缺", exact=True)).to_be_visible()
            first_fund = fund_locator("000001")
            first_fund.get_by_role("button", name="收益依据").click()
            evidence = page.get_by_role("dialog", name=f"基金收益依据 · {fund_names['000001']}")
            evidence.get_by_label("期末金额（元）").fill("110")
            evidence.get_by_role("checkbox").check()
            evidence.get_by_role("button", name="保存收益依据").click()
            expect(evidence).not_to_be_visible()
            second_fund = holding("000002")
            write("PUT", f"/api/portfolio/{second_fund['id']}/fund-period", {
                "basis": "closing_amount", "amount": 110, "confirmed": True,
                "nav_date": second_fund["fund_nav_date"], "previous_nav_date": second_fund["fund_previous_nav_date"],
            })
            page.reload()

            def assert_yields():
                portfolio = read("/api/portfolio")
                by_code = {row["code"]: row for row in portfolio["holdings"]}
                mixed_stock = by_code["sh600000"]
                self.assertEqual((mixed_stock["shares"], mixed_stock["day_profit"]), (200, 300))
                self.assertEqual(portfolio["summary"]["today_profit"], 300)
                expect(mixed.get_by_text("+¥300.00", exact=True)).to_be_visible()
                self.assertEqual([by_code[code]["day_profit"] for code in fund_names], [10, 10])
                self.assertEqual(by_code["000001"]["market"]["record_id"], MARKET_RECORDS["000001"])
                self.assertEqual(by_code["000002"]["market"]["record_id"], MARKET_RECORDS["000002"])
                groups = portfolio["summary"]["fund_daily_by_date"]
                self.assertEqual(groups, [
                    {"nav_date": today.isoformat(), "profit": 10, "missing_count": 1, "incomplete": True},
                    {"nav_date": (today - timedelta(days=1)).isoformat(), "profit": 10,
                     "missing_count": 1, "incomplete": True},
                ])
                fund_totals = page.get_by_role("region", name="基金净值日收益")
                for group in groups:
                    line = fund_totals.get_by_text(group["nav_date"], exact=False)
                    expect(line).to_contain_text("+¥10.00")
                    expect(line).to_contain_text("1 只缺失或净值日期不同")
                expect(fund_totals.get_by_text("+¥22.00", exact=True)).to_have_count(0)

            assert_yields()
            page.reload()
            assert_yields()
            final_entries = read("/api/transactions")
            self.assertEqual(len(final_entries), 4)
            page.goto(BASE + "/transactions")
            target_row = page.locator(f'tr[data-row-key="{second_id}"]')
            # The first row in the filtered table is the audited transaction on mobile too.
            page.get_by_placeholder("代码 / 名称检索").fill("600036")
            expect(protected).to_have_count(2)
            target_row.get_by_role("button", name="撤销交易", exact=True).click()
            reversal = page.get_by_role("dialog", name="撤销交易")
            reversal.get_by_label("撤销原因").fill("验收重复买入")
            held_reversal = []

            def hold_reversal(route):
                request_path = urlsplit(route.request.url).path.rstrip("/")
                if route.request.method == "POST" and request_path.endswith(f"/transactions/{second_id}/reversal"):
                    held_reversal.append(route)
                else:
                    route.continue_()

            page.route("**/api/transactions/**", hold_reversal)
            with page.expect_request(
                lambda request: request.method == "POST"
                and urlsplit(request.url).path.rstrip("/").endswith(f"/transactions/{second_id}/reversal")
            ):
                reversal.get_by_role("button", name="确认撤销").click()
            expect(reversal.locator(".ant-btn-loading")).to_be_visible()
            self.assertEqual(len(held_reversal), 1)
            response = held_reversal[0].fetch()
            self.assertEqual(response.status, 200)
            held_reversal[0].abort("timedout")
            expect(reversal.get_by_text("尚未确认撤销结果，可原样重试。")).to_be_visible()
            page.unroute("**/api/transactions/**", hold_reversal)
            with page.expect_request(lambda req: req.method == "POST" and req.url.endswith("/reversal")) as retry:
                reversal.get_by_role("button", name="原样重试").click()
            self.assertEqual(retry.value.headers["idempotency-key"], held_reversal[0].request.headers["idempotency-key"])
            self.assertEqual(retry.value.post_data, held_reversal[0].request.post_data)
            expect(target_row.get_by_text("已撤销", exact=True)).to_be_visible()
            target_row.get_by_role("button", name="撤销记录").click()
            audit_dialog = page.get_by_role("dialog", name="撤销记录")
            expect(audit_dialog.get_by_text("验收重复买入", exact=True)).to_be_visible()
            audit_dialog.get_by_role("button", name=re.compile("close", re.I)).click()
            replayed_holding = holding("sh600036")
            self.assertEqual((replayed_holding["shares"], replayed_holding["cost_price"],
                              replayed_holding["realized_profit"]), (100, 12.02, 0))
            self.assertIsNone(replayed_holding["day_profit"])
            final_entries = read("/api/transactions")
            page.reload()
            expect(target_row.get_by_text("已撤销", exact=True)).to_be_visible()
            page.goto(BASE + "/portfolio")
            assert_yields()
            old_access = read("/api/access")
            with page.expect_response("**/api/logout") as logout:
                page.get_by_role("button", name="退出登录").click()
            self.assertEqual(logout.value.status, 204)
            page.wait_for_url(BASE + "/")
            self.assertEqual(context.request.get(BASE + "/api/access").status, 403)
            self.sign_in(page, email)
            new_access = read("/api/access")
            self.assertNotEqual(new_access["workspace_session"], old_access["workspace_session"])
            self.assertEqual(new_access["trade_retry_scope"], old_access["trade_retry_scope"])
            assert_yields()
            self.assertEqual(read("/api/transactions"), final_entries)
            self.assertEqual(holding("sh600036")["shares"], 100)
            page.goto(BASE + "/transactions")
            expect(protected).to_have_count(3)
            expect(target_row.get_by_text("已撤销", exact=True)).to_be_visible()
            print(profile, "A-01–A-04 and reversal: API and UI agree after refresh and re-login", flush=True)

    def seed_fund_workspace(self, page, context, email):
        self.register(page, email)

        def request(method, path, data=None):
            access = context.request.get(BASE + "/api/access")
            self.assertEqual(access.status, 200)
            response = context.request.fetch(BASE + path, method=method, data=data,
                headers={"X-Workspace-Session": access.json()["workspace_session"]})
            self.assertEqual(response.status, 200, response.text())
            return response.json()

        names = {"000001": "独立验收基金甲", "000002": "超长基金名称验收全球均衡配置人民币交易型开放式指数证券投资基金联接基金"}
        for code, amount in (("000001", 110), ("000002", 220)):
            request("POST", "/api/portfolio", {
                "type": "fund", "code": code, "name": names[code],
                "holding_amount": amount, "yield_rate": 0,
            })
        holdings = {row["code"]: row for row in request("GET", "/api/portfolio")["holdings"]}
        self.save_fund_via_api(request, holdings["000001"], 110)
        return request, holdings

    @staticmethod
    def save_fund_via_api(request, fund, amount):
        request("PUT", f"/api/portfolio/{fund['id']}/fund-period", {
            "basis": "closing_amount", "amount": amount, "confirmed": True,
            "nav_date": fund["fund_nav_date"], "previous_nav_date": fund["fund_previous_nav_date"],
        })

    def assert_fund_groups(self, page, request, holdings):
        data = request("GET", "/api/portfolio")
        by_code = {row["code"]: row for row in data["holdings"]}
        self.assertEqual([by_code[code]["day_profit"] for code in holdings], [10, 20])
        region = page.get_by_role("region", name="基金净值日收益")
        for code, profit in (("000001", 10), ("000002", 20)):
            date = holdings[code]["fund_nav_date"]
            self.assertIn({"nav_date": date, "profit": profit, "incomplete": True, "missing_count": 1},
                          data["summary"]["fund_daily_by_date"])
            expect(region.get_by_text(date, exact=False)).to_contain_text(f"+¥{profit}.00")
        self.assertEqual(len(data["summary"]["fund_daily_by_date"]), 2)

    def test_second_fund_basis_round_trip_via_real_api(self):
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            with browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 900}) as context:
                page = context.new_page()
                request, holdings = self.seed_fund_workspace(page, context, "fund-data@example.org")
                self.assertIsNone(holdings["000002"]["day_profit"])
                self.save_fund_via_api(request, holdings["000002"], 220)
                page.reload()
                self.assert_fund_groups(page, request, holdings)
                row = page.locator(f'tr[data-row-key="{holdings["000002"]["id"]}"]')
                expect(row.get_by_text("+¥20.00", exact=True)).to_be_visible()
                expect(page.get_by_test_id("fund-card-000002")).to_have_count(0)

    def test_mobile_second_fund_button_save_refresh_and_relogin(self):
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            for width in (320, 360, 390, 430):
                with self.subTest(width=width), browser.new_context(ignore_https_errors=True,
                    viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True,
                ) as context:
                    page = context.new_page()
                    email = f"fund-ui-{width}@example.org"
                    request, holdings = self.seed_fund_workspace(page, context, email)
                    target = holdings["000002"]
                    page.reload()
                    card = page.get_by_test_id("fund-card-000002")
                    expect(card.get_by_role("heading")).to_have_text(target["name"])
                    expect(card.get_by_text(target["fund_nav_date"], exact=True)).to_be_visible()
                    expect(card.get_by_text("¥220.00", exact=True)).to_be_visible()
                    document_width = page.evaluate("document.documentElement.scrollWidth")
                    if document_width != width:
                        overflow = page.evaluate("""width => Array.from(document.querySelectorAll('body *'))
                            .filter(node => node.getBoundingClientRect().right > width + 2)
                            .slice(0, 20).map(node => [node.tagName, String(node.className), node.getBoundingClientRect().right])
                        """, width)
                        self.fail(f"{document_width}px document at {width}px: {overflow}")
                    button = card.get_by_role("button", name="收益依据", exact=True)
                    button.tap()
                    dialog = page.get_by_role("dialog", name=f'基金收益依据 · {target["name"]}')
                    expect(dialog.get_by_text("000002", exact=True)).to_be_visible()
                    expect(dialog.get_by_text(f'{target["fund_previous_nav_date"]} 至 {target["fund_nav_date"]}')).to_be_visible()
                    expect(dialog.get_by_text(target["quote_source"], exact=True)).to_be_visible()
                    expect(dialog.get_by_text("基金平台对账记录")).to_be_visible()
                    expect(dialog.get_by_text("缺少有效确认依据")).to_be_visible()
                    amount = dialog.get_by_label("期末金额（元）")
                    amount.tap()
                    expect(amount).to_be_focused()
                    expect(amount).to_have_attribute("inputmode", "decimal")
                    # Shrink the viewport while the numeric input has focus to exercise the keyboard layout.
                    page.set_viewport_size({"width": width, "height": 440})
                    amount.fill("220")
                    amount.press("Tab")
                    confirm = dialog.get_by_role("checkbox")
                    expect(confirm).to_be_focused()
                    confirm.press("Space")
                    save = dialog.get_by_role("button", name="保存收益依据")
                    expect(save).to_be_in_viewport()
                    with page.expect_response(f'**/api/portfolio/{target["id"]}/fund-period') as saved:
                        save.tap()
                    self.assertEqual(saved.value.status, 200)
                    self.assertEqual(saved.value.request.post_data_json["amount"], 220)
                    expect(dialog).not_to_be_visible()
                    page.set_viewport_size({"width": width, "height": 844})
                    page.reload()
                    expect(card.get_by_text("+¥20.00", exact=True)).to_be_visible()
                    self.assert_fund_groups(page, request, holdings)
                    with page.expect_response("**/api/logout") as logout:
                        page.get_by_role("button", name="退出登录").tap()
                    self.assertEqual(logout.value.status, 204)
                    page.wait_for_url(BASE + "/")
                    self.assertEqual(context.request.get(BASE + "/api/access").status, 403)
                    self.sign_in(page, email)
                    expect(card.get_by_text("+¥20.00", exact=True)).to_be_visible()
                    self.assert_fund_groups(page, request, holdings)
                    button.press("Enter")
                    expect(dialog.get_by_text("依据完整，已核算收益")).to_be_visible()
                    dialog.get_by_label("期末金额（元）").press("Escape")
                    expect(dialog).not_to_be_visible()
                    expect(button).to_be_focused()
                    print(f"mobile {width}px second fund touch save, refresh and relogin PASS", flush=True)

    def test_desktop_and_mobile(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for profile in ("desktop", "mobile"):
                with self.subTest(profile=profile):
                    self.workflow(browser, profile)
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
