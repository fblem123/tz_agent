"""Verify PostgreSQL data isolation with two independently authenticated clients."""
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

key = "isolated-workspace-fixture-signing-key"
os.environ.update(
    WORKSPACE_ISOLATION="true", WORKSPACE_SESSION_SECRET=key,
    DATABASE_URL=f"postgresql+psycopg://postgres:obs-fixture@127.0.0.1:{os.environ['OBS_TEST_PG']}/workspace_isolation",
)
from main import app
from routers.mcp_access import sign_token
from services.portfolio_queries import QueryIntent

BASE = "https://workspace.test"
login = "/internal/workspace-login"
quote_time = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d%H%M%S")
prices = {"sh600036": {"price": 10, "quote_time": quote_time}}


def enter(client, username):
    result = client.post(login, headers={"X-Tzagent-Login-Secret": key, "X-Tzagent-Workspace-User": username})
    assert result.status_code == 204, result.text
    access = client.get("/api/access")
    assert access.status_code == 200, access.text
    client.headers["X-Workspace-Session"] = access.json()["workspace_session"]


def checked(response, status=200):
    assert response.status_code == status, (response.status_code, response.text)
    return response.json() if status != 204 else None


def ask(client):
    response = client.post("/api/assistant/query", json={"question": "查询仓位"})
    assert response.status_code == 200 and "event: result" in response.text, response.text
    return response.text


with TestClient(app, base_url=BASE) as alice, patch("routers.portfolio.fetch_stocks", AsyncMock(return_value=prices)), \
     patch("routers.watchlist.fetch_stocks", AsyncMock(return_value=prices)), \
     patch("services.assistant_portfolio.fetch_stocks", AsyncMock(return_value=prices)):
    checked(alice.get("/api/portfolio"), 403)
    checked(alice.post(login, headers={"X-Tzagent-Workspace-User": "alice"}), 403)
    bob = TestClient(app, base_url=BASE)
    app.state.assistant_model = type("Model", (), {"intent": AsyncMock(return_value=QueryIntent(
        operation="top_weights", limit=5, explanation_focus="answer"))})()
    enter(alice, "alice")
    enter(bob, "bob")
    holding = checked(alice.post("/api/portfolio", json={
        "type": "stock", "code": "600036", "name": "ALICE_ONLY", "shares": 5, "cost_price": 6,
    }))
    watch = checked(alice.post("/api/watchlist", json={"type": "stock", "code": "600036", "name": "ALICE_ONLY"}))
    preset = checked(alice.post("/api/strategy/presets", json={"name": "ALICE_ONLY", "settings": {"pe_max": 7}}))
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    headers = {"Idempotency-Key": str(uuid4())}
    trade = {"action": "buy", "type": "stock", "code": "600036", "date": day, "shares": 1, "price": 10}
    first = checked(alice.post("/api/transactions", headers=headers, json=trade))
    assert checked(bob.get("/api/portfolio"))["holdings"] == []
    for path in ("/api/watchlist", "/api/transactions", "/api/strategy/presets"):
        assert checked(bob.get(path)) == []
    checked(bob.delete(f"/api/portfolio/{holding['id']}"), 404)
    checked(bob.delete(f"/api/watchlist/{watch['id']}"), 404)
    checked(bob.delete(f"/api/strategy/presets/{preset['id']}"), 404)
    checked(bob.delete(f"/api/transactions/{first['id']}"), 404)
    assert "ALICE_ONLY" in ask(alice) and "ALICE_ONLY" not in ask(bob)
    mcp_query = "/mcp/portfolio?operation=top_weights&limit=2"
    checked(alice.get(mcp_query), 401)
    alice_token = checked(alice.post("/api/mcp/token"))["token"]
    bob_token = checked(bob.post("/api/mcp/token"))["token"]
    alice_view = checked(bob.get(mcp_query, headers={"Authorization": "Bearer " + alice_token}))
    assert [row["name"] for row in alice_view["rows"]] == ["ALICE_ONLY"]
    assert "market" not in alice_view["rows"][0]
    assert checked(alice.get(mcp_query, headers={"Authorization": "Bearer " + bob_token}))["rows"] == []
    expired = alice_token.split(".")[0] + ".1700000000"
    checked(alice.get(mcp_query, headers={"Authorization": f"Bearer {expired}.{sign_token(key, expired)}"}), 401)
    checked(alice.get(mcp_query, headers={"Authorization": "Bearer " + alice_token + "0"}), 401)
    checked(alice.get(mcp_query + "&limit=21", headers={"Authorization": "Bearer " + alice_token}), 422)
    assert "ALICE_ONLY" not in bob.get("/api/portfolio/export/csv").text
    assert len(checked(alice.get("/api/portfolio"))["holdings"]) == 1
    checked(bob.post("/api/transactions", headers=headers, json={**trade, "shares": 2}))
    assert checked(alice.get("/api/transactions"))[0]["shares"] == 1
    assert checked(bob.get("/api/transactions"))[0]["shares"] == 2
    checked(bob.get("/api/portfolio", headers={"X-Workspace-Session": alice.headers["X-Workspace-Session"]}), 409)
    sid = bob.cookies["tz_workspace_session"]
    bob.cookies.clear()
    bob.cookies.set("tz_workspace_session", alice.cookies["tz_workspace_session"][:64] + sid[64:])
    checked(bob.get("/api/access"), 403)
    checked(alice.post("/api/logout"), 204)
    checked(alice.get("/api/access"), 403)
    enter(alice, "alice")
    assert len(checked(alice.get("/api/portfolio"))["holdings"]) == 1
    credentials = {"username": "New.User", "password": "fixture-long-password"}
    proxy = {"X-Tzagent-Login-Secret": key, "X-Tzagent-Auth-Client": "192.0.2.10"}
    register = "/internal/workspace/login/register"
    native_login = "/internal/workspace/login/account"
    bob.cookies.clear()
    checked(bob.post(register, json=credentials), 403)
    checked(bob.post(register, headers=proxy, json={**credentials, "password": "short"}), 422)
    checked(bob.post(register, headers=proxy, json=credentials), 204)
    nonce = checked(bob.get("/api/access"))["workspace_session"]
    bob.headers["X-Workspace-Session"] = nonce
    assert checked(bob.get("/api/portfolio"))["holdings"] == []
    checked(bob.post(register, headers=proxy, json=credentials), 409)
    checked(bob.post("/api/logout"), 204)
    checked(bob.post(native_login, headers=proxy, json={**credentials, "password": "invalid"}), 401)
    checked(bob.post(native_login, headers=proxy, json={**credentials, "username": "new.user"}), 204)
    assert checked(bob.get("/api/access"))["workspace_session"] != nonce
    with patch.dict(os.environ, {"WORKSPACE_RESERVED_USERS": "reserve.me"}):
        checked(bob.post(register, headers=proxy, json={**credentials, "username": "reserve.me"}), 409)
    for _ in range(2):
        checked(bob.post(register, headers=proxy, json=credentials), 409)
    checked(bob.post(register, headers=proxy, json=credentials), 429)
    bob.close()
print("PASS isolated workspaces and MCP bearer scopes, account registration, login and throttling")
