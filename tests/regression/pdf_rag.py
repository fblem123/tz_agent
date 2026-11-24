import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import text

def pdf_bytes(pages):
    pdf = PdfWriter()
    for i, content in enumerate(pages):
        page = pdf.add_blank_page(500, 500)
        if content:
            pdf.add_outline_item("Risk section", i)
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({
                    NameObject("/F1"): DictionaryObject({
                        NameObject("/Type"): NameObject("/Font"),
                        NameObject("/Subtype"): NameObject("/Type1"),
                        NameObject("/BaseFont"): NameObject("/Helvetica"),
                    }),
                }),
            })
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 30 400 Td ({content}) Tj ET".encode())
            page[NameObject("/Contents")] = pdf._add_object(stream)
    buf = io.BytesIO()
    pdf.write(buf)
    return buf.getvalue()

class Provider(BaseHTTPRequestHandler):
    failure = False
    def log_message(self, *_):
        pass
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/embeddings":
            response = {"data": [{"index": i, "embedding": [1, .25, .5]} for i, _ in enumerate(data["input"])]}
        else:
            args = json.loads(data["messages"][1]["content"])
            selected = next((row for row in args["evidence"] if "Demand slowdown" in row["text"]), None)
            selections = [{"id": selected["id"], "quote": "Demand slowdown."}] if selected else []
            if args["question"] == "forged":
                selections = [{"id": 0, "quote": "Invented."}]
            response = {"choices": [{"message": {"content": json.dumps({"selections": selections})}}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

with tempfile.TemporaryDirectory() as temp:
    temp = Path(temp)
    fixture = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=fixture.serve_forever, daemon=True).start()
    port = fixture.server_port
    storage = temp / "objects"
    os.environ.update(
        DATABASE_URL=f"sqlite:///{temp / 'portfolio.db'}", RAG_SOURCE_DIR="", RAG_STORAGE_DIR=str(storage),
        RAG_DATABASE_URL=f"postgresql+psycopg://postgres:obs-fixture@127.0.0.1:{os.environ['TEST_PG_PORT']}/verify_pdf",
        AI_OWNER_ACCESS_TOKEN="integration-fixture-" * 3, AI_SESSION_SECURE="false",
        AI_MODEL_URL=f"http://127.0.0.1:{port}/chat", AI_MODEL_NAME="fixture", AI_MODEL_API_KEY="fixture",
        RAG_EMBEDDING_URL=f"http://127.0.0.1:{port}/embeddings", RAG_EMBEDDING_NAME="fixture",
        RAG_EMBEDDING_API_KEY="fixture", RAG_EMBEDDING_DIMENSIONS="3", RAG_EMBEDDING_REVISION="1",
    )
    from main import app
    from services.research.index import DDL
    from services.research.providers import Embeddings

    import psycopg
    with psycopg.connect(f"postgresql://postgres:obs-fixture@127.0.0.1:{os.environ['TEST_PG_PORT']}/verify_pdf") as conn:
        for statement in DDL[:4]:
            conn.execute(statement)

    endpoint = "/api/assistant/research"
    doc_data = pdf_bytes([None, "Demand slowdown. Higher costs."])
    blank = pdf_bytes([None])
    with TestClient(app) as client:
        def upload_file(data, name):
            return client.post(endpoint + "/documents", params={"filename": name}, content=data,
                               headers={"Content-Type": "application/pdf"})
        assert upload_file(doc_data, "test.pdf").status_code == 401
        assert client.post("/api/assistant/session", json={"access_token": os.environ["AI_OWNER_ACCESS_TOKEN"]}).status_code == 204

        def wait_for(predicate, timeout=45):
            until = time.monotonic() + timeout
            while time.monotonic() < until:
                response = client.get(endpoint + "/documents")
                assert response.status_code == 200, response.text
                data = response.json()
                if predicate(data):
                    return data
                time.sleep(.15)
            raise AssertionError(data)

        wait_for(lambda data: data["index_ready"])
        assert upload_file(doc_data, "../x.pdf").status_code == 415
        assert upload_file(b"not pdf", "x.pdf").status_code == 415
        assert upload_file(b"%PDF-1.7" + b"x" * (10 * 1024 * 1024), "x.pdf").status_code == 413
        first = upload_file(doc_data, "研报.pdf")
        assert first.status_code == 202, first.text
        doc_id = first.json()["id"]
        repeated = upload_file(doc_data, "另一个名字.pdf")
        assert repeated.json() == {"id": doc_id, "status": "queued", "duplicate": True}, repeated.text
        assert upload_file(blank, "扫描件.pdf").status_code == 202
        assert upload_file(pdf_bytes([None] * 101), "超页.pdf").status_code == 202
        data = wait_for(lambda data: len(data["documents"]) == 3 and all(d["status"] in ("ready", "failed") for d in data["documents"]))
        docs = {doc["filename"]: doc for doc in data["documents"]}
        assert docs["研报.pdf"]["page_count"] == 2 and docs["研报.pdf"]["text_page_count"] == 1, data
        assert "OCR" in docs["扫描件.pdf"]["reason"], data
        assert "100 页" in docs["超页.pdf"]["reason"], data

        def ask(question):
            return client.post(endpoint + "/ask", json={"question": question, "document_ids": [doc_id]})
        answer = ask("risk")
        assert answer.status_code == 200, answer.text
        quote, = answer.json()["citations"]
        assert (quote["page"], quote["line_start"], quote["section"]) == (2, 1, "Risk section"), quote
        assert ask("forged").json()["citations"] == []
        url = f"{endpoint}/documents/{doc_id}"
        assert client.get(f"{url}/source", params={"version": quote["version"], "page": 2}).text == "Demand slowdown. Higher costs."
        assert client.get(url + "/pdf").content == doc_data
        assert client.get(f"{url}/source", params={"version": quote["version"], "page": 0}).status_code == 422
        assert client.post(url + "/retry").status_code == 409
        scan_id = docs["扫描件.pdf"]["id"]
        assert client.post(f"{endpoint}/documents/{scan_id}/retry").status_code == 204
        # Swap the embedding adapter to a new operator-declared revision.
        os.environ["RAG_EMBEDDING_REVISION"] = "2"
        index = app.state.research
        index.embeddings = Embeddings.load(index.embeddings.http)
        def indexed_revision():
            with psycopg.connect(os.environ["RAG_DATABASE_URL"].replace("+psycopg", "")) as conn:
                return conn.execute(
                    "SELECT status, embedding_revision FROM research_document WHERE id = %s", (doc_id,),
                ).fetchone()
        wait_for(lambda _: indexed_revision() == ("ready", "2"))
        assert ask("risk").json()["citations"][0]["document_id"] == doc_id
        assert client.delete(url).status_code == 202
        assert client.get(url + "/pdf").status_code == 404
        assert ask("risk").status_code == 409
        wait_for(lambda data: all(doc["id"] != doc_id for doc in data["documents"]))
        with psycopg.connect(os.environ["RAG_DATABASE_URL"].replace("+psycopg", "")) as conn:
            assert conn.execute("SELECT count(*) FROM research_chunk WHERE document_id = %s", (doc_id,)).fetchone()[0] == 0
        assert not (storage / (doc_id.replace("-", "") + ".pdf")).exists()
    fixture.shutdown()
print("PDF RAG: migration, auth, upload, limits, dedup, parsing, pgvector retrieval, page citation and delete passed")
