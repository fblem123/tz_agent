"""Browser acceptance against the real private workspace API and PostgreSQL."""
import re
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE = "https://web"
PASSWORD = "Test8./x"
SYMBOL = "验收银行"
SUBMIT = re.compile(r"确\s*定")
SIGN_IN = re.compile(r"^登\s*录$")


class Acceptance(unittest.TestCase):
    def workflow(self, browser, profile):
        email = f"{profile}@example.org"
        options = {"viewport": {"width": 1440, "height": 900}} if profile == "desktop" else {
            "viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True,
        }
        with browser.new_context(ignore_https_errors=True, **options) as context:
            page = context.new_page()

            def account_request(method, path):
                access = context.request.get(BASE + "/api/access")
                self.assertEqual(access.status, 200)
                return context.request.fetch(BASE + path, method=method, headers={
                    "X-Workspace-Session": access.json()["workspace_session"],
                })
            def read(path):
                response = account_request("GET", path)
                self.assertEqual(response.status, 200)
                return response.json()

            def equity():
                summary = read("/api/portfolio")["summary"]
                self.assertEqual((summary["total_assets"], summary["total_cost"], summary["total_profit"],
                                  summary["today_profit"]), (1200, 1002, 198, 198))

            def open_trade():
                page.get_by_role("button", name="记一笔", exact=False).first.click()
                return page.get_by_role("dialog", name="快捷交易 / 建仓入账")

            def fill_stock(dialog, shares, price):
                dialog.get_by_role("combobox").last.fill("600036")
                page.locator(".ant-select-dropdown:visible").get_by_text(SYMBOL, exact=True).click()
                dialog.locator('input[id$="price"]').fill(str(price))
                dialog.locator('input[id$="shares"]').fill(str(shares))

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
            expect(page.get_by_text("添加股票或公募基金", exact=False)).to_be_visible()
            self.assertEqual(read("/api/portfolio")["holdings"], [])
            print(profile, "registration and empty portfolio PASS", flush=True)

            page.goto(BASE + "/transactions")
            dialog = open_trade()
            fill_stock(dialog, 100, 10)
            dialog.locator('input[id$="fee"]').fill("2")
            submit = dialog.get_by_role("button", name=SUBMIT)
            held = []
            page.route("**/api/transactions", lambda route: held.append(route)
                       if route.request.method == "POST" else route.continue_())
            submit.click()
            expect(dialog.locator(".ant-btn-loading")).to_be_visible()
            self.assertEqual(len(held), 1)
            key = held[0].request.headers["idempotency-key"]
            self.assertEqual(held[0].fetch().status, 200)
            held[0].abort("timedout")
            warning = dialog.get_by_text("尚未确认提交结果，请勿重复创建，可原样重试")
            expect(warning).to_be_visible()
            page.unroute("**/api/transactions")
            page.reload()
            expect(warning).to_be_visible()
            with page.expect_request(lambda request: request.method == "POST"
                                     and request.url.endswith("/api/transactions")) as replay:
                dialog.get_by_role("button", name="原样重试").click()
            self.assertEqual(replay.value.headers["idempotency-key"], key)
            self.assertEqual(replay.value.post_data, held[0].request.post_data)
            expect(page.get_by_role("dialog", name="交易已入账")).to_be_visible()
            expect(dialog).not_to_be_visible()
            self.assertEqual(len(read("/api/transactions")), 1)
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
            expect(page.get_by_text("+¥198.00", exact=True).first).to_be_visible()

            page.goto(BASE + "/transactions")
            dialog = open_trade()
            fill_stock(dialog, 5, 9)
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
            fill_stock(dialog, 100, 10)
            dialog.get_by_role("button", name=SUBMIT).click()
            expect(dialog).not_to_be_visible()
            protected = page.get_by_role("row").filter(has_text="已联动")
            expect(protected).to_have_count(2)
            expect(protected.get_by_role("button")).to_have_count(0)
            expect(protected.get_by_text("已同步至持仓，不可直接编辑或删除")).to_have_count(2)
            entries = read("/api/transactions")
            second_id = max(row["id"] for row in entries)
            blocked = account_request("DELETE", f"/api/transactions/{second_id}")
            self.assertEqual(blocked.status, 409)
            self.assertEqual(blocked.json()["code"], "SYNCED_TRANSACTION_IMMUTABLE")

            def assert_protected_state():
                self.assertEqual(read("/api/transactions"), entries)
                self.assertEqual(read("/api/portfolio")["holdings"][0]["shares"], 200)

            page.reload()
            expect(protected).to_have_count(2)
            assert_protected_state()
            page.get_by_role("button", name="退出登录").click()
            page.goto(BASE + "/?action=login")
            login = page.get_by_role("dialog", name="登录个人工作台")
            login.get_by_label("邮箱或用户名").fill(email)
            login.get_by_label("密码", exact=True).fill(PASSWORD)
            login.get_by_role("button", name=SIGN_IN).click()
            expect(page.get_by_role("heading", name="持仓总览", exact=True)).to_be_visible()
            expect(page.get_by_text(SYMBOL, exact=True)).to_be_visible()
            assert_protected_state()
            print(profile, "unsynced edits, synced deletion rejection, reload and relogin PASS", flush=True)

    def test_desktop_and_mobile(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for profile in ("desktop", "mobile"):
                with self.subTest(profile=profile):
                    self.workflow(browser, profile)
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
