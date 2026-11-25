import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/embedding":
            data = {"data": [{"index": i, "embedding": [1, .3, .5]} for i, _ in enumerate(payload["input"])]}
        else:
            evidence = json.loads(payload["messages"][1]["content"])
            ids = [item["id"] for item in evidence["metrics"]][:1]
            selections = [{"id": row["id"], "quote": "Risk: inventory increased."}
                          for row in evidence["evidence"] if "Risk: inventory increased." in row["text"]][:1]
            if evidence["topic"] == "slow":
                time.sleep(5)
            if evidence["topic"] == "fabricate":
                ids = ["invented_number"]
            data = {"choices": [{"message": {"content": json.dumps({"metric_ids": ids, "selections": selections})}}]}
        self.send_response(200)
        self.end_headers()
        try:
            self.wfile.write(json.dumps(data).encode())
        except BrokenPipeError:
            pass

def wait(fetch, done, limit=70):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        data = fetch()
        if done(data):
            return data
        time.sleep(.3)
    raise AssertionError(data)

def teardown(process):
    process.terminate()
    try:
        process.wait(8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    notes = tmp / "notes"
    notes.mkdir()
    (notes / "risk.md").write_text("# Risks\n\nRisk: inventory increased.", encoding="utf8")
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    host = f"http://127.0.0.1:{provider.server_port}"
    pg = f"postgresql+psycopg://postgres:obs-fixture@127.0.0.1:{os.environ['PG_TEST_PORT']}/report_observability"
    os.environ.update(
        DATABASE_URL=f"sqlite:///{tmp / 'local.db'}", RAG_DATABASE_URL=pg, REPORT_DATABASE_URL=pg,
        REPORT_BROKER_URL=f"redis://127.0.0.1:{os.environ['REDIS_TEST_PORT']}/0",
        REPORT_CHAT_REVISION="fixture-v1", REPORT_MAX_MICRO_USD="100",
        REPORT_EMBED_CALL_MAX_MICRO_USD="20", REPORT_CHAT_CALL_MAX_MICRO_USD="30",
        RAG_SOURCE_DIR=str(notes), RAG_EMBEDDING_URL=host + "/embedding", RAG_EMBEDDING_NAME="fixture",
        RAG_EMBEDDING_API_KEY="fixture", RAG_EMBEDDING_DIMENSIONS="3", RAG_EMBEDDING_REVISION="fixture-v1",
        AI_MODEL_URL=host + "/chat", AI_MODEL_NAME="fixture", AI_MODEL_API_KEY="fixture",
        AI_SESSION_SECURE="false", AI_OWNER_ACCESS_TOKEN="report-integration-fixture-" * 3,
    )
    from database import SessionLocal
    from models import Holding
    from main import app
    import psycopg
    base = "/api/assistant/reports"
    with TestClient(app) as client:
        assert client.get(base).status_code == 401
        assert client.post("/api/assistant/session", json={"access_token": os.environ["AI_OWNER_ACCESS_TOKEN"]}).status_code == 204
        with SessionLocal() as db:
            db.add(Holding(type="fund", code="fixture", name="Fixture", holding_amount=125.75))
            db.commit()
        library = wait(lambda: client.get("/api/assistant/research/documents").json(),
                       lambda data: data.get("documents") and data["documents"][0]["status"] == "ready")
        doc = library["documents"][0]["id"]
        scope = {"mode": "portfolio", "topic": "portfolio and risk", "asset_type": "fund",
                 "document_ids": [doc], "request_id": str(uuid.uuid4())}
        created = client.post(base, json=scope)
        assert created.status_code == 202, created.text
        run_id = created.json()["id"]
        assert client.post(base, json=scope).json()["id"] == run_id
        assert client.post(base, json={**scope, "topic": "changed"}).status_code == 409
        doomed = client.post(base, json={**scope, "request_id": str(uuid.uuid4())}).json()["id"]
        assert client.post(f"{base}/{doomed}/cancel", json={}).status_code == 204
        assert client.post(f"{base}/{doomed}/cancel", json={}).status_code == 204
        assert client.get(f"{base}/{doomed}").json()["status"] == "cancelled"
        assert client.get(f"{base}/{uuid.uuid4()}").status_code == 404
        # Simulate an abrupt stop after the first attempt was durably claimed.
        with psycopg.connect(pg.replace("+psycopg", "")) as db:
            db.execute("UPDATE report_run SET status = 'running', steps = %s::jsonb WHERE id = %s",
                       (json.dumps({"scope": {"label": "范围", "status": "running", "attempt": 1}}), run_id))
        executable = Path(os.sys.executable).with_name("celery")
        cmd = [str(executable), "-A", "report_worker:celery"]
        with open(tmp / "worker.log", "w+") as worker_log, open(tmp / "beat.log", "w+") as beat_log:
            worker = subprocess.Popen(cmd + ["worker", "--concurrency=1", "--loglevel=INFO"], stdout=worker_log, stderr=worker_log)
            beat = subprocess.Popen(cmd + ["beat", "--loglevel=INFO", "--schedule", str(tmp / "beat")], stdout=beat_log, stderr=beat_log)
            try:
                final = wait(lambda: client.get(f"{base}/{run_id}").json(),
                             lambda data: data["status"] in ("failed", "succeeded"))
                assert final["status"] == "succeeded", final
                assert final["steps"]["scope"]["attempt"] == 2 and final["step_no"] == 7
                assert final["model_calls"] == 2 and final["tool_calls"] == 2 and final["reserved"] == 50
                report = final["report"]
                assert next(item["value"] for item in report["metrics"] if item["id"] == "valuation_total") is None
                assert next(item["value"] for item in report["metrics"] if item["id"] == "unvalued") == 1
                assert report["citations"][0]["quote"] == "Risk: inventory increased."
                assert report["data_cutoff"]["portfolio"] and report["data_cutoff"]["research_retrieved_at"]
                events = client.get(f"{base}/{run_id}/events")
                assert "event: progress" in events.text and "event: done" in events.text
                assert "125.75" not in events.text
                slow = client.post(base, json={**scope, "document_ids": [], "topic": "slow", "request_id": str(uuid.uuid4())})
                assert slow.status_code == 202, slow.text
                slow_id = slow.json()["id"]
                wait(lambda: client.get(f"{base}/{slow_id}").json(),
                     lambda data: data["steps"].get("draft", {}).get("status") == "running")
                assert client.post(f"{base}/{slow_id}/cancel", json={}).status_code == 204
                stopped = client.get(f"{base}/{slow_id}").json()
                assert stopped["status"] == "cancelled" and stopped["steps"]["draft"]["status"] == "cancelled"
                assert stopped["report"] is None
                forged = client.post(base, json={**scope, "document_ids": [], "topic": "fabricate", "request_id": str(uuid.uuid4())})
                assert forged.status_code == 202, forged.text
                fail_id = forged.json()["id"]
                invalid = wait(lambda: client.get(f"{base}/{fail_id}").json(),
                               lambda data: data["status"] in ("failed", "succeeded"))
                assert invalid["status"] == "failed" and invalid["report"] is None, invalid
                assert "指标" in invalid["error"]
            except BaseException:
                for log in (worker_log, beat_log):
                    log.seek(0)
                    print(log.read()[-5000:])
                raise
            finally:
                teardown(beat)
                teardown(worker)
    provider.shutdown()
print("Celery/Redis/PostgreSQL report integration passed")
