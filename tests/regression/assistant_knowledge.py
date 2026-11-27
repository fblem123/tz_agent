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
from features.assistant.knowledge import EvidenceLine, KnowledgeAnswer, chunk_document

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
    model.generate.return_value = KnowledgeAnswer(answer="上限为百分之二十。",
        evidence=[EvidenceLine(source_id=1, line=1)])
    result = ask(client, "风险预算上限是多少？")
    cite = result["citations"][0]
    assert (cite["heading"], cite["start_line"], cite["end_line"]) == ("仓位管理 / 风险预算", 4, 4), cite
    assert cite["quote"] == "单一行业的风险预算上限为百分之二十。"
    sent = json.loads(model.generate.call_args.args[0].text)
    assert sent["sources"] == [{"id": 1, "lines": {"1": "单一行业的风险预算上限为百分之二十。"}}], sent
    assert "资料" in model.generate.call_args.args[0].instructions
    model.generate.return_value = KnowledgeAnswer(answer="伪造", evidence=[EvidenceLine(source_id=6, line=1)])
    assert ask(client, "风险预算", "error")["code"] == "model_failed"
    model.generate.return_value = KnowledgeAnswer(answer="伪造",
        evidence=[EvidenceLine(source_id=1, line=4)])
    assert ask(client, "风险预算", "error")["code"] == "model_failed"
    model.generate.return_value = KnowledgeAnswer(answer="", evidence=[])
    assert not ask(client, "风险预算的执行人是谁")["citations"]
    model.generate.reset_mock()
    assert not ask(client, "geothermal")["citations"]
    model.generate.assert_not_awaited()
    assert client.put(detail, json={**document, "content": "铜矿库存需要逐日核对。"}).status_code == 200
    assert not ask(client, "风险预算")["citations"]
    model.generate.assert_not_awaited()
    model.generate.return_value = KnowledgeAnswer(answer="逐日核对。",
        evidence=[EvidenceLine(source_id=1, line=1)])
    assert ask(client, "铜矿库存")["citations"][0]["excerpt"].startswith("铜矿")
    assert client.delete(detail).status_code == 204
    assert client.get(detail).status_code == 404
    model.generate.reset_mock()
    assert not ask(client, "铜矿库存")["citations"]
    model.generate.assert_not_awaited()
    history = client.get(f"/api/assistant/conversations/{thread}").json()
    assert history[0]["result"]["citations"][0]["excerpt"] == cite["excerpt"]
cleaned = list(chunk_document(
    "---\ntitle: ignored\n---\n# 章节\n正文\n<!-- 注释\n# 跳过\n-->\n```txt\n# 示例\n```\n后续说明", True,
))
assert [(chunk["start_line"], chunk["end_line"], chunk["heading"]) for chunk in cleaned] == [
    (5, 5, "章节"), (9, 12, "章节"),
], cleaned
assert "# 示例" in cleaned[1]["content"] and "跳过" not in str(cleaned)
print("PASS knowledge CRUD, duplicate validation, Chinese retrieval, citations, no evidence and history snapshots")
