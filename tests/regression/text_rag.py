import json
import os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import text

class Provider(BaseHTTPRequestHandler):
    requests = []
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append((self.path, body))
        if self.path == "/embeddings":
            if any("失败标记" in item for item in body["input"]):
                response = {"data": []}
            else:
                response = {"data": [{"index": i, "embedding": [1.0, float(i), 0.5]}
                                     for i, _ in enumerate(body["input"])]}
        else:
            assert body["response_format"]["json_schema"]["strict"]
            payload = json.loads(body["messages"][1]["content"])
            if payload["question"] == "风险是什么":
                evidence = payload["evidence"]
                assert all("其他研报" not in item["text"] and "私密" not in item["text"] for item in evidence)
                row = next(item for item in evidence if "需求放缓" in item["text"])
                selections = [{"id": row["id"], "quote": "需求放缓。 汇率波动。"}]
            elif payload["question"] == "伪造引用":
                selections = [{"id": -1, "quote": "不在检索结果中。"}]
            elif payload["question"] == "篡改文本":
                selections = [{"id": payload["evidence"][0]["id"], "quote": "原文从来没有出现这句话。"}]
            else:
                selections = []
            response = {"choices": [{"message": {"content": json.dumps({"selections": selections})}}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    notes = root / "notes"
    notes.mkdir()
    source = notes / "公司研报.md"
    source.write_text("# 风险\n\n需求放缓。\n汇率波动。\n", encoding="utf-8")
    (notes / "其他.txt").write_text("其他研报，不在此次范围。", encoding="utf-8")
    (notes / "bad.txt").write_bytes(b"\xff")
    (notes / "retry.txt").write_text("失败标记", encoding="utf-8")
    port = int(os.environ["TEST_PG_PORT"])
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    os.environ.update(
        DATABASE_URL=f"sqlite:///{root / 'portfolio.db'}",
        RAG_DATABASE_URL=f"postgresql+psycopg://postgres:obs-fixture@127.0.0.1:{port}/text_retest",
        RAG_SOURCE_DIR=str(notes), RAG_EMBEDDING_URL=f"http://127.0.0.1:{provider.server_port}/embeddings",
        RAG_EMBEDDING_NAME="fixture-embed", RAG_EMBEDDING_API_KEY="fixture", RAG_EMBEDDING_DIMENSIONS="3",
        RAG_EMBEDDING_REVISION="1", RAG_EMBEDDING_RETRIES="0",
        AI_MODEL_URL=f"http://127.0.0.1:{provider.server_port}/chat", AI_MODEL_NAME="fixture-chat",
        AI_MODEL_API_KEY="fixture", AI_MODEL_RETRIES="0", AI_SESSION_SECURE="false",
        AI_OWNER_ACCESS_TOKEN="integration-only-" * 4,
    )
    from main import app

    def wait_for(client, predicate, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            response = client.get("/api/assistant/research/documents")
            assert response.status_code == 200, response.text
            data = response.json()
            docs = {row["filename"]: row for row in data["documents"]}
            if predicate(docs):
                return docs
            time.sleep(0.25)
        raise AssertionError(data)

    base = "/api/assistant/research"
    with TestClient(app) as client:
        assert client.get(base + "/documents").status_code == 401
        assert client.post(base + "/ask", json={"question": "风险是什么", "document_ids": []}).status_code == 401
        assert client.post("/api/assistant/session", json={"access_token": os.environ["AI_OWNER_ACCESS_TOKEN"]}).status_code == 204
        docs = wait_for(client, lambda docs: len(docs) == 4 and all(docs.get(name, {}).get("status") == "ready" for name in ("公司研报.md", "其他.txt")))
        assert docs["bad.txt"]["status"] == "failed" and "UTF-8" in docs["bad.txt"]["reason"]
        doc = docs["公司研报.md"]["id"]
        def ask(question, ids=None):
            return client.post(base + "/ask", json={"question": question, "document_ids": ids or [doc]})
        res = ask("风险是什么")
        assert res.status_code == 200, res.text
        result = res.json()
        citation, = result["citations"]
        assert citation["filename"] == "公司研报.md" and citation["section"] == "风险"
        assert (citation["line_start"], citation["line_end"]) == (3,4) and result["answer"] == "需求放缓。 汇率波动。"
        url = f"{base}/documents/{doc}/source?version={citation['version']}"
        assert client.get(url).text == source.read_text(encoding="utf-8")
        for question in ["无证据", "伪造引用", "篡改文本"]:
            assert ask(question).json()["citations"] == []
        assert ask("未授权", ["99999999-1234-1234-1234-123456789999"]).status_code == 409
        before = len([p for p,_ in Provider.requests if p == "/embeddings"])
        app.state.research.sync_error = None
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(lambda _: ask("无证据").status_code, range(2))) == [200, 200]
        assert len([p for p,_ in Provider.requests if p == "/embeddings"]) >= before + 2
        source.write_text("# 更新\n\n风险是库存。", encoding="utf-8")
        (notes / "其他.txt").unlink()
        docs = wait_for(client, lambda docs: "其他.txt" not in docs and docs.get("公司研报.md",{}).get("status") == "ready")
        assert docs["公司研报.md"]["id"] == doc
        assert client.get(url).status_code == 404
        source.unlink()
        wait_for(client, lambda docs: "公司研报.md" not in docs and docs.get("retry.txt",{}).get("status") == "failed", timeout=45)
        assert ask("无证据").status_code == 409
        retry_id = docs["retry.txt"]["id"]
        assert client.post(f"{base}/documents/{retry_id}/retry", json={}).status_code == 204
    provider.shutdown()
print("research PostgreSQL/pgvector integration passed")
