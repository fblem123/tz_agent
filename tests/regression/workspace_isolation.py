"""Verify PostgreSQL data isolation with two independently authenticated clients."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from shared.errors import ApplicationError
from fastapi.testclient import TestClient
from sqlalchemy import text

key = "isolated-workspace-fixture-signing-key"
os.environ.update(
    WORKSPACE_ISOLATION="true", WORKSPACE_SESSION_SECRET=key,
    DATABASE_URL=f"postgresql+psycopg://postgres:obs-fixture@127.0.0.1:{os.environ['OBS_TEST_PG']}/workspace_isolation",
)
from database import engine, initialize_workspace
from main import app
from features.assistant.mcp_api import sign_token
from features.assistant.schemas import QueryIntent
from features.workspace.accounts import CODE_ATTEMPTS, CODE_TTL, digest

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


# Simulate an older schema without the history table before application startup.
legacy_schema = "workspace_" + "f" * 48
with engine.begin() as conn:
    conn.exec_driver_sql(f"CREATE SCHEMA {legacy_schema}")

with TestClient(app, base_url=BASE) as alice, patch("features.portfolio.service.fetch_stocks", AsyncMock(return_value=prices)), \
     patch("features.watchlist.service.fetch_stocks", AsyncMock(return_value=prices)), \
     patch("features.assistant.portfolio.fetch_stocks", AsyncMock(return_value=prices)):
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass(:relation)"), {"relation": f"{legacy_schema}.assistant_turns"})
    checked(alice.get("/api/portfolio"), 403)
    checked(alice.post(login, headers={"X-Tzagent-Workspace-User": "alice"}), 403)
    bob = TestClient(app, base_url=BASE)
    app.state.assistant_model = type("Model", (), {"generate": AsyncMock(return_value=QueryIntent(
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
    checked(bob.post("/api/transactions/bulk-delete", json={"ids": [first["id"]]}), 404)
    applied = checked(alice.post("/api/transactions", headers={"Idempotency-Key": str(uuid4())},
                                 json={**trade, "sync_portfolio": True}))
    reversal_url = f"/api/transactions/{applied['id']}/reversal"
    reversal_body = {"reason": "测试撤销"}
    checked(bob.post(reversal_url, headers={"Idempotency-Key": str(uuid4())}, json=reversal_body), 404)
    checked(alice.post(reversal_url, headers={"Idempotency-Key": str(uuid4())}, json=reversal_body))
    assert checked(alice.get(reversal_url))["actor"] == alice.cookies["tz_workspace_session"].split(".")[0]
    checked(bob.get(reversal_url), 404)
    assert checked(alice.get("/api/portfolio"))["holdings"][0]["shares"] == 5
    assert "ALICE_ONLY" in ask(alice) and "ALICE_ONLY" not in ask(bob)
    history = "/api/assistant/conversations"
    thread = str(uuid4())
    assert checked(alice.get(history)) == []
    for question in ("我的持仓排行", "重新查询持仓"):
        response = alice.post("/api/assistant/query", json={"question": question, "conversation_id": thread})
        assert response.status_code == 200 and "event: done" in response.text and "turn_id" in response.text
    assert checked(alice.get(history))[0]["id"] == thread
    turns = checked(alice.get(f"{history}/{thread}"))
    assert [turn["question"] for turn in turns] == ["我的持仓排行", "重新查询持仓"]
    assert "ALICE_ONLY" in str(turns)
    assert checked(bob.get(history)) == []
    checked(bob.get(f"{history}/{thread}"), 404)
    checked(TestClient(app, base_url=BASE).get(history), 403)
    documents = "/api/assistant/documents"
    source = {"title": "内部规则", "filename": "policy.md", "content": "# 计划\n专用政策关键词仅属于甲工作台。"}
    created_document = checked(alice.post(documents, json=source), 201)
    document_path = f"{documents}/{created_document['id']}"
    checked(bob.get(document_path), 404)
    checked(bob.put(document_path, json=source), 404)
    checked(bob.delete(document_path), 404)
    assert checked(bob.get(documents)) == []
    isolated_answer = bob.post("/api/assistant/query", json={"mode": "knowledge", "question": "专用政策关键词"})
    assert isolated_answer.status_code == 200 and "资料库里没有足够依据" in isolated_answer.text
    assert "event: done" in isolated_answer.text

    checked(bob.post(documents, json=source), 201)
    assert checked(alice.get(document_path))["content"] == source["content"]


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
    proxy = {"X-Tzagent-Login-Secret": key, "X-Tzagent-Auth-Client": "192.0.2.10"}
    register = "/internal/workspace/login/register"
    send_code = register + "/code"
    native_login = "/internal/workspace/login/account"
    address = "new.user@example.org"
    credentials = {"email": "New.User@Example.ORG", "password": "eight-8!"}
    smtp_config = {
        "WORKSPACE_SMTP_HOST": "smtp.example.org", "WORKSPACE_SMTP_FROM": "sender@example.org",
        "WORKSPACE_SMTP_USERNAME": "sender@example.org", "WORKSPACE_SMTP_PASSWORD": "fixture",
    }
    bob.cookies.clear()
    checked(bob.post(register, json={**credentials, "code": "012345"}), 403)
    checked(bob.post(register, headers=proxy, json={"username": "new.user", "password": credentials["password"]}), 422)
    checked(bob.post(register, headers=proxy, json={**credentials, "code": "012345"}), 422)
    checked(bob.post(send_code, headers=proxy, json={"email": "no-address"}), 422)
    checked(bob.post(send_code, headers=proxy, json=credentials), 503)
    with patch.dict(os.environ, smtp_config), patch("features.workspace.accounts.send_verification_code") as mail:
        mail.side_effect = ApplicationError(503, "fixture failure")
        checked(bob.post(send_code, headers=proxy, json=credentials), 503)
        mail.side_effect = None
        checked(bob.post(send_code, headers=proxy, json=credentials), 204)
        assert mail.call_args.args[1] == address
        code = mail.call_args.args[2]
        wrong = "012345" if code != "012345" else "012346"
        checked(bob.post(send_code, headers=proxy, json=credentials), 429)
        checked(bob.post(register, headers=proxy, json={**credentials, "password": "seven-7", "code": code}), 422)
        checked(bob.post(register, headers=proxy, json={**credentials, "password": "x" * 13, "code": code}), 422)
        checked(bob.post(register, headers=proxy, json={**credentials, "code": wrong}), 422)
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT attempts FROM workspace_auth.email_codes")) == 1
        checked(bob.post(register, headers=proxy, json={**credentials, "code": code}), 204)
        nonce = checked(bob.get("/api/access"))["workspace_session"]
        bob.headers["X-Workspace-Session"] = nonce
        assert checked(bob.get("/api/portfolio"))["holdings"] == []
        checked(bob.post(register, headers=proxy, json={**credentials, "code": code}), 422)
        checked(bob.post(send_code, headers=proxy, json=credentials), 204)
        assert mail.call_count == 2
        checked(bob.post("/api/logout"), 204)
        checked(bob.post(native_login, headers=proxy, json={**credentials, "password": "invalid"}), 401)
        checked(bob.post(native_login, headers=proxy, json={**credentials, "email": address}), 204)
        assert checked(bob.get("/api/access"))["workspace_session"] != nonce

        reset = "/internal/workspace/login/reset"
        old_cookie = bob.cookies.get("tz_workspace_session")
        mail_count = mail.call_count
        checked(bob.post(reset + "/code", headers=proxy, json={"email": "unknown@example.org"}), 204)
        assert mail.call_count == mail_count
        checked(bob.post(reset + "/code", headers=proxy, json=credentials), 204)
        reset_code = mail.call_args.args[2]
        assert mail.call_args.kwargs == {"reset": True}
        checked(bob.post(reset + "/code", headers=proxy, json=credentials), 204)
        assert mail.call_count == mail_count + 1
        replacement = {**credentials, "password": "Ab3./qw12345", "code": reset_code}
        checked(bob.post(register, headers=proxy, json=replacement), 422)
        checked(bob.post(reset, headers=proxy, json={**replacement, "password": "x" * 13}), 422)
        checked(bob.post(reset, headers=proxy, json=replacement), 204)
        checked(bob.post(reset, headers=proxy, json=replacement), 422)
        checked(bob.get("/api/access", headers={"Cookie": f"tz_workspace_session={old_cookie}"}), 403)
        checked(bob.post(native_login, headers=proxy, json=credentials), 401)
        checked(bob.post(native_login, headers=proxy, json={k: replacement[k] for k in ("email", "password")}), 204)
        reset_nonce = checked(bob.get("/api/access"))["workspace_session"]
        assert checked(bob.get("/api/portfolio", headers={"X-Workspace-Session": reset_nonce}))["holdings"] == []


        for email, failure in (("expired@example.org", "expired"), ("locked@example.org", "locked")):
            checked(bob.post(send_code, headers=proxy, json={"email": email}), 204)
            code = mail.call_args.args[2]
            if failure == "expired":
                with engine.begin() as conn:
                    conn.execute(text("UPDATE workspace_auth.email_codes SET issued_at = issued_at - :ttl"), {"ttl": CODE_TTL})
            else:
                wrong = "012345" if code != "012345" else "012346"
                for _ in range(CODE_ATTEMPTS):
                    checked(bob.post(register, headers=proxy, json={**credentials, "email": email, "code": wrong}), 422)
            checked(bob.post(register, headers=proxy, json={**credentials, "email": email, "code": code}), 422)

        email = "race@example.org"
        checked(bob.post(send_code, headers=proxy, json={"email": email}), 204)
        code = mail.call_args.args[2]

        def submit_once(_):
            client = TestClient(app, base_url=BASE)
            try:
                return client.post(register, headers=proxy, json={**credentials, "email": email, "code": code}).status_code
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(submit_once, range(2))) == [204, 422]

    with engine.begin() as conn:
        identity = "a" * 64
        initialize_workspace(identity, conn)
        conn.execute(text("""
            INSERT INTO workspace_auth.accounts (username, identity, salt, password_hash)
            VALUES ('legacy.user', :identity, :salt, :hash)
        """), {"identity": identity, "salt": b"x" * 16, "hash": digest(credentials["password"], b"x" * 16)})
    checked(bob.post(native_login, headers=proxy, json={
        "username": "Legacy.User", "password": credentials["password"],
    }), 204)
    bob.close()
print("PASS isolated workspaces, email signup and login, code expiry/attempts/race, legacy accounts and MCP scopes")
