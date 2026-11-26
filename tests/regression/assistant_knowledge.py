"""Knowledge persistence, lexical retrieval and citation verification with a fake model."""
import json
import os
import tempfile
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient

tmp = tempfile.TemporaryDirectory()
os.environ.update(DATABASE_URL=f"sqlite:///{tmp.name}/knowledge.db", AI_SESSION_SECURE="false",
                  AI_OWNER_ACCESS_TOKEN="knowledge-fixture-" * 3)
from main import app
from services.assistant_knowledge import KnowledgeAnswer

path = "/api/assistant/documents"
query = "/api/assistant/query"
thread = str(uuid4())

def ask(client, question, expected_event="result"):
    response = client.post(query, json={"mode": "knowledge", "question": question, "conversation_id": thread})
    assert response.status_code == 200, response.text
    frames = dict((event[7:], json.loads(data[6:])) for event, data in
                  (frame.splitlines() for frame in response.text.strip().split("\n\n")))
    assert expected_event in frames, frames
    if expected_event == "result":
        assert "done" in frames
    return frames[expected_event]

with TestClient(app) as client:
    assert client.get(path).status_code == 401
    assert client.post("/api/assistant/session", json={"access_token": os.environ["AI_OWNER_ACCESS_TOKEN"]}).status_code == 204
    document = {"title": "策略规则", "filename": "策略.md", "content": "# 仓位管理\n\n## 风险预算\n单一行业的风险预算上限为百分之二十。\n"}
    assert client.post(path, json={**document, "filename": "report.pdf"}).status_code == 422
    assert client.post(path, json={**document, "content": "   "}).status_code == 422
    created = client.post(path, json=document)
    assert created.status_code == 201, created.text
    record = created.json()
    detail = path + "/" + record["id"]
    assert client.post(path, json={**document, "title": "重复资料"}).status_code == 409
    assert client.get(path).json()[0]["id"] == record["id"]
    assert client.get(detail).json()["content"] == document["content"]

    model = AsyncMock()
    app.state.assistant_model = model
    model.structured.return_value = KnowledgeAnswer(answer="上限为百分之二十。", citations=[1])
    result = ask(client, "风险预算上限是多少？")
    cite = result["citations"][0]
    assert (cite["heading"], cite["start_line"], cite["end_line"]) == ("仓位管理 / 风险预算", 4, 4), cite
    sent = json.loads(model.structured.call_args.args[1])
    assert sent["sources"] == [{"id": 1, "text": "单一行业的风险预算上限为百分之二十。"}], sent
    assert "资料" in model.structured.call_args.args[0]
    model.structured.return_value = KnowledgeAnswer(answer="伪造", citations=[6])
    assert ask(client, "风险预算", "error")["code"] == "model_failed"
    model.structured.reset_mock()
    assert not ask(client, "geothermal")["citations"]
    model.structured.assert_not_awaited()
    assert client.put(detail, json={**document, "content": "铜矿库存需要逐日核对。"}).status_code == 200
    assert not ask(client, "风险预算")["citations"]
    model.structured.assert_not_awaited()
    model.structured.return_value = KnowledgeAnswer(answer="逐日核对。", citations=[1])
    assert ask(client, "铜矿库存")["citations"][0]["excerpt"].startswith("铜矿")
    assert client.delete(detail).status_code == 204
    assert client.get(detail).status_code == 404
    model.structured.reset_mock()
    assert not ask(client, "铜矿库存")["citations"]
    model.structured.assert_not_awaited()
    history = client.get(f"/api/assistant/conversations/{thread}").json()
    assert history[0]["result"]["citations"][0]["excerpt"] == cite["excerpt"]
print("PASS knowledge CRUD, duplicate validation, Chinese retrieval, citations, no evidence and history snapshots")
