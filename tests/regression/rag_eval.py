"""Upload a public fixture corpus and assess evidence retrieval in an isolated ledger."""
import argparse
import json
import os
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--baseline", action="store_true", help="Report numbers without enforcing current thresholds")
args = parser.parse_args()
fixtures = Path(__file__).with_name("rag")

with tempfile.TemporaryDirectory() as directory:
    os.environ.update(DATABASE_URL=f"sqlite:///{directory}/rag.db", AI_SESSION_SECURE="false",
                      AI_OWNER_ACCESS_TOKEN="rag-evaluation-fixture-" * 2, WORKSPACE_ISOLATION="false")
    from features.assistant.knowledge import retrieve
    from main import app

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
        for item in questions:
            sources = retrieve(item["question"])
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
        print(json.dumps({"uploaded_documents": len(files), "questions": len(questions),
                          "first_evidence": [first, known], "top5_evidence": [within, known],
                          "unanswerable_rejected": [rejected, unknown], "cases": results}, ensure_ascii=False))
        if not args.baseline:
            assert first * 5 >= known * 4 and within == known and rejected == unknown, results
