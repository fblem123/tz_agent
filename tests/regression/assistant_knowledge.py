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
from features.assistant.knowledge import EvidenceLine, GroundedClaim, KnowledgeAnswer, chunk_document, retrieve

path = "/api/assistant/documents"
query = "/api/assistant/query"
thread = str(uuid4())

def grounded(text, source=1, line=1, missing=None):
    return KnowledgeAnswer(claims=[GroundedClaim(text=text, evidence=[EvidenceLine(source_id=source, line=line)])],
                           missing=missing or [])


def ask(client, question, expected_event="result", conversation_id=thread):
    response = client.post(query, json={"mode": "knowledge", "question": question, "conversation_id": conversation_id})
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
    model.generate.return_value = grounded("上限为百分之二十。")
    result = ask(client, "风险预算上限是多少？")
    cite = result["citations"][0]
    assert result["message"] == "上限为百分之二十。 [1]"
    assert (cite["heading"], cite["start_line"], cite["end_line"]) == ("仓位管理 / 风险预算", 4, 4), cite
    assert cite["quote"] == "单一行业的风险预算上限为百分之二十。"
    sent = json.loads(model.generate.call_args.args[0].text)
    assert sent["sources"] == [{"id": 1, "lines": {"1": "单一行业的风险预算上限为百分之二十。"}}], sent
    for invalid in (grounded("伪造", source=6), grounded("伪造", line=4), grounded("上限为 80%。")):
        model.generate.return_value = invalid
        assert ask(client, "风险预算", "error")["code"] == "model_failed"
    model.generate.return_value = grounded("上限为百分之二十。", missing=["执行人"])
    follow_up = ask(client, "那上限和执行人呢？")
    assert follow_up["message"].endswith("资料未能确认：执行人")
    assert json.loads(model.generate.call_args.args[0].text)["previous_questions"] == ["风险预算上限是多少？"]
    model.generate.reset_mock()
    assert not ask(client, "那执行人呢？", conversation_id=str(uuid4()))["citations"]
    model.generate.assert_not_awaited()
    model.generate.return_value = KnowledgeAnswer(claims=[], missing=["执行人"])
    assert not ask(client, "风险预算的执行人是谁")["citations"]
    assert "previous_questions" not in json.loads(model.generate.call_args.args[0].text)
    model.generate.reset_mock()
    assert not ask(client, "geothermal")["citations"]
    model.generate.assert_not_awaited()
    assert client.put(detail, json={**document, "content": "铜矿库存需要逐日核对。"}).status_code == 200
    assert not ask(client, "风险预算")["citations"]
    model.generate.assert_not_awaited()
    model.generate.return_value = grounded("逐日核对。")
    assert ask(client, "铜矿库存")["citations"][0]["excerpt"].startswith("铜矿")
    assert client.delete(detail).status_code == 204
    assert client.get(detail).status_code == 404
    model.generate.reset_mock()
    assert not ask(client, "铜矿库存")["citations"]
    model.generate.assert_not_awaited()
    history = client.get(f"/api/assistant/conversations/{thread}").json()
    assert history[0]["result"]["citations"][0]["excerpt"] == cite["excerpt"]
    assert client.post(path, json={**document, "content": (
        "## 备份维护\n增量备份每晚执行。\n\n上线期间必须冻结写入。\n\n## 其他\n测试环境随时可重建。"
    )}).status_code == 201
    matches = retrieve("增量备份什么时候执行")
    assert matches[0]["excerpt"] == "增量备份每晚执行。", matches
    assert any(source["excerpt"] == "上线期间必须冻结写入。" for source in matches), matches
    assert all(source["heading"] != "其他" for source in matches), matches

cleaned = list(chunk_document(
    "---\ntitle: ignored\n---\n# 章节\n正文\n<!-- 注释\n# 跳过\n-->\n```txt\n# 示例\n```\n后续说明", True,
))
assert [(chunk["start_line"], chunk["end_line"], chunk["heading"]) for chunk in cleaned] == [
    (5, 5, "章节"), (9, 12, "章节"),
], cleaned
assert "# 示例" in cleaned[1]["content"] and "跳过" not in str(cleaned)
print("PASS knowledge CRUD, duplicate validation, Chinese retrieval, citations, no evidence and history snapshots")
