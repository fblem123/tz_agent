import asyncio
import os
import time
from types import SimpleNamespace
from main import app
from features.assistant.api import COOKIE, _sign

async def check():
    token = b"d" * 32
    os.environ["AI_OWNER_ACCESS_TOKEN"] = token.decode()
    entered, cancelled = asyncio.Event(), asyncio.Event()
    async def slow(question):
        entered.set()
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()
    app.state.assistant_model = SimpleNamespace(generate=slow)
    app.state.assistant_industries = {}
    proof = f"owner.{int(time.time()) + 60}.fixture"
    cookie = f"{COOKIE}={proof}.{_sign(token, proof)}".encode()
    body = b'{"question":"top_weights"}'
    requests = asyncio.Queue()
    await requests.put({"type": "http.request", "body": body, "more_body": False})
    sent = []
    async def send(message):
        sent.append(message)
    scope = {"type":"http", "method":"POST", "path":"/api/assistant/query", "root_path":"",
             "scheme":"http", "http_version":"1.1", "query_string":b"",
             "headers":[(b"cookie", cookie), (b"content-type", b"application/json")]}
    task = asyncio.create_task(app(scope, requests.get, send))
    await asyncio.wait_for(entered.wait(), 2)
    await requests.put({"type": "http.disconnect"})
    await asyncio.wait_for(task, 2)
    assert cancelled.is_set() and b"event: status" in sent[1]["body"] and len(sent) == 2
    print("ASGI disconnect cancellation passed")

asyncio.run(check())
