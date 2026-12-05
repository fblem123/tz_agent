"""Upload a public fixture corpus and assess evidence retrieval in an isolated ledger."""
import argparse
import json
import os
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from fastapi.testclient import TestClient

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--require-vectors", action="store_true", help="Require the real local semantic search model")
parser.add_argument("--baseline", action="store_true", help="Report numbers without enforcing current thresholds")
args = parser.parse_args()
fixtures = Path(__file__).with_name("rag")

with tempfile.TemporaryDirectory() as directory:
    os.environ.update(DATABASE_URL=f"sqlite:///{directory}/rag.db", AI_SESSION_SECURE="false",
                      AI_OWNER_ACCESS_TOKEN="rag-evaluation-fixture-" * 2, WORKSPACE_ISOLATION="false")
    from database import engine
    from features.assistant.knowledge import retrieve
    from integrations.model import embeddings
    from main import app

    if args.require_vectors:
        assert embeddings.enabled(), "Set RAG_EMBEDDING_DIR to run the real vector checks"

    with TestClient(app) as client:
        assert client.post("/api/assistant/session", json={"access_token": os.environ["AI_OWNER_ACCESS_TOKEN"]}).status_code == 204
        files = sorted((fixtures / "资料").glob("*.md"))
        for file in files:
            response = client.post("/api/assistant/documents", json={
                "title": file.stem, "filename": file.name, "content": file.read_text(),
            })
            assert response.status_code == 201, response.text
        questions = json.loads((fixtures / "questions.json").read_text())
        if not args.baseline:
            questions += json.loads((fixtures / "held_out.json").read_text())
        first, within, known, rejected, unknown = 0, 0, 0, 0, 0
        results = []
        elapsed = []
        for item in questions:
            started = perf_counter()
            sources = retrieve(item["question"])
            elapsed.append((perf_counter() - started) * 1000)
            if "file" not in item:
                unknown += 1
                rejected += not sources
                results.append({"id": item["id"], "no_evidence": not sources})
                continue
            known += 1
            rank = next((i for i, source in enumerate(sources, 1)
                         if source["filename"] == item["file"] and item["evidence"] in source["excerpt"]), None)
            first += rank == 1
            within += rank is not None
            results.append({"id": item["id"], "rank": rank})
        semantic_probe = None
        if embeddings.enabled():
            question = "券商返回消息中断，是否会扣两次？"
            target = "相同幂等键与内容只生效一次"
            with patch.object(embeddings, "enabled", return_value=False):
                lexical_sources = retrieve(question)
            hybrid_sources = retrieve(question)
            semantic_probe = {
                "lexical": any(target in source["excerpt"] for source in lexical_sources),
                "hybrid": any(target in source["excerpt"] for source in hybrid_sources),
            }
            assert semantic_probe == {"lexical": False, "hybrid": True}, semantic_probe
        print(json.dumps({"uploaded_documents": len(files), "questions": len(questions),
                          "first_evidence": [first, known], "top5_evidence": [within, known],
                          "unanswerable_rejected": [rejected, unknown],
                          "mrr": round(sum(1 / row["rank"] for row in results if row.get("rank")) / known, 3),
                          "cold_retrieval_ms": round(elapsed[0], 1),
                          "median_warm_retrieval_ms": round(sorted(elapsed[1:])[len(elapsed[1:]) // 2], 1),
                          "semantic_probe": semantic_probe, "cases": results}, ensure_ascii=False))
        if not args.baseline:
            assert first * 5 >= known * 4 and within == known and rejected == unknown, results
    engine.dispose()
