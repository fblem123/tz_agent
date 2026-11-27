import asyncio
import json
import os
import tempfile
import threading
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_URL=f"sqlite:///{tmp.name}/test.db", AI_SESSION_SECURE="false")
os.environ["AI_OWNER_ACCESS_TOKEN"] = "test-only-" * 5
from fastapi.testclient import TestClient
from database import SessionLocal
from main import app
from models import Holding
from features.assistant import portfolio as assistant_portfolio
from integrations.model.providers import DeepSeekAdapter, ModelConfig
from features.assistant.service import classify_question
from shared.generation import ModelError

class Provider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/chat/completions"
        assert self.headers["Authorization"] == "Bearer fixture-token"
        assert body["response_format"]["json_schema"]["strict"]
        question = body["messages"][1]["content"]
        if question == "failure":
            self.send_error(503)
            return
        operation = question if question in ("missing_quotes", "industry_summary", "top_weights") else "unsupported"
        content = {"operation": operation, "limit": 5 if operation == "top_weights" else None,
                   "explanation_focus": "data_coverage"}
        if question == "injected":
            content["user_id"] = "other"
        encoded = json.dumps({"choices": [{"message": {"content": json.dumps(content)}}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(encoded)

def login(client):
    assert client.post("/api/assistant/session", json={"access_token": "x" * 32}).status_code == 401
    response = client.post("/api/assistant/session", json={"access_token": os.environ["AI_OWNER_ACCESS_TOKEN"]})
    assert response.status_code == 204 and "HttpOnly" in response.headers["set-cookie"]

def events(client, question):
    response = client.post("/api/assistant/query", json={"question": question})
    assert response.status_code == 200 and "text/event-stream" in response.headers["content-type"]
    return {part.splitlines()[0][7:]: json.loads(part.splitlines()[1][6:]) for part in response.text.strip().split("\n\n")}

with TestClient(app) as client:
    assert client.get("/api/assistant/status").json() == dict(model_configured=False, session_configured=True, authenticated=False)
    assert client.post("/api/assistant/query", json={"question": "top_weights"}).status_code == 401
    login(client)
    assert events(client, "top_weights")["error"]["code"] == "model_unconfigured"

server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update(AI_MODEL_URL=f"http://127.0.0.1:{server.server_port}/chat/completions",
                  AI_MODEL_NAME="fixture-model", AI_MODEL_API_KEY="fixture-token", AI_MODEL_RETRIES="0")
china = timezone(timedelta(hours=8))
timestamp = datetime.now(china).strftime("%Y%m%d%H%M%S")
stale = (datetime.now(china) - timedelta(days=10)).strftime("%Y%m%d%H%M%S")
stock = AsyncMock(return_value={"sh600036": {"price": 20, "quote_time": timestamp}, "sh600900": {"price": 50, "quote_time": stale}})
fund = AsyncMock(return_value={"000001": {"nav": 1.3, "nav_date": datetime.now(china).date().isoformat()}})
with patch.object(assistant_portfolio, "fetch_stocks", stock), patch.object(assistant_portfolio, "fetch_funds", fund), TestClient(app) as client:
    app.state.assistant_industries = {"stock:sh600036": "银行"}
    with SessionLocal() as db:
        db.add_all([
            Holding(type="stock", code="sh600036", shares=10),
            Holding(type="stock", code="sh600900", shares=400),
            Holding(type="fund", code="000001", holding_amount=600),
            Holding(type="fund", code="110011", holding_amount=300),
        ])
        db.commit()
    login(client)
    assert client.post("/api/assistant/query", json={"question": "a" * 1001}).status_code == 422
    assert client.post("/api/assistant/query", json={"question": "ok", "user_id": "other"}).status_code == 422
    assert client.post("/api/assistant/query", content=b"x" * 8193, headers={"Content-Type":"application/json"}).status_code == 413
    ranking = events(client, "top_weights")
    assert "done" in ranking and [row["weight_pct"] for row in ranking["result"]["rows"]] == [75, 25]
    assert ranking["result"]["unvalued_count"] == 2
    missing = events(client, "missing_quotes")["result"]
    assert {row["quote_status"] for row in missing["rows"]} == {"missing", "stale"}
    assert missing["quote_coverage"][0]["newest"].startswith(timestamp[:4])
    industry = events(client, "industry_summary")["result"]
    assert [row["industry"] for row in industry["rows"]] == [None, "银行"]
    assert industry["missing_field_counts"]["industry"] == 3
    assert events(client, "risk")["result"]["rows"] == []
    assert events(client, "injected")["error"]["code"] == "model_failed"
    assert events(client, "failure")["error"]["code"] == "model_unavailable"
    assert stock.await_count == fund.await_count == 3
    async def slow(_):
        await asyncio.sleep(5)
    with patch.object(app.state.assistant_model, "generate", slow), patch("features.assistant.api.REQUEST_TIMEOUT", 0.01):
        assert events(client, "top_weights")["error"]["code"] == "request_timeout"
server.shutdown()
print("assistant integration checks passed")


async def check_deepseek_json_output():
    adapter = DeepSeekAdapter(ModelConfig(
        "deepseek_chat", "https://api.deepseek.com/chat/completions", "deepseek-v4-pro", "fixture-token", 10, 0, 1,
    ), None)
    valid = '{"operation":"top_weights","limit":5,"explanation_focus":"answer"}'
    with patch("integrations.model.providers.tracked_attempt", new_callable=AsyncMock) as post:
        post.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": valid}}]}
        assert (await classify_question(adapter, "我的前五个仓位")).limit == 5
        _, request, *_ = post.call_args.args
        assert request["response_format"] == {"type": "json_object"}
        assert request["thinking"] == {"type": "disabled"}
        assert "示例 JSON" in request["messages"][0]["content"]
        for reason, content in (("stop", " "), ("length", valid), ("stop", valid.replace("5", "50"))):
            post.return_value = {"choices": [{"finish_reason": reason, "message": {"content": content}}]}
            try:
                await classify_question(adapter, "fixture")
            except ModelError:
                continue
            raise AssertionError("Invalid or truncated DeepSeek content passed validation")


asyncio.run(check_deepseek_json_output())
print("DeepSeek JSON output checks passed")
