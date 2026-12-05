"""Exercise canonical asset writes with independent PostgreSQL connections."""
import concurrent.futures
import os
from datetime import date
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import event, text

os.environ.update(WORKSPACE_ISOLATION="true", WORKSPACE_SESSION_SECRET="asset-concurrency-fixture-key-000000000")
from database import engine, workspace_schema
from main import app

KEY = os.environ["WORKSPACE_SESSION_SECRET"]
BASE = "https://test.local"


def member(username):
    client = TestClient(app, base_url=BASE)
    response = client.post("/internal/workspace-login", headers={"X-Tzagent-Login-Secret": KEY,
                                                                "X-Tzagent-Workspace-User": username})
    assert response.status_code == 204
    nonce = client.get("/api/access").json()["workspace_session"]
    client.headers["X-Workspace-Session"] = nonce
    return client


def race(first, second, *, at_db_lock=False):
    barrier = Barrier(2)
    database_barrier = Barrier(2)
    connections = set()
    def before_lock(conn, _cursor, statement, *_args):
        if statement.startswith("SELECT pg_advisory_xact_lock(hashtextextended"):
            connections.add(conn.connection.driver_connection.info.backend_pid)
            database_barrier.wait(timeout=5)
    if at_db_lock:
        event.listen(engine, "before_cursor_execute", before_lock)
    def submit(call):
        barrier.wait(timeout=5)
        return call()
    try:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(submit, call) for call in (first, second)]
            results = [future.result(timeout=15) for future in futures]
        if at_db_lock:
            assert len(connections) == 2
        return results
    finally:
        if at_db_lock:
            event.remove(engine, "before_cursor_execute", before_lock)


def create(client, path, code):
    return client.post("/api/" + path, json={"type": "stock", "code": code, "shares": 0, "cost_price": 0})


def buy(client, code, shares, price, key=None):
    return client.post("/api/transactions", headers={"Idempotency-Key": key or str(uuid4())}, json={
        "type": "stock", "code": code, "shares": shares, "price": price, "action": "buy",
        "date": date.today().isoformat(), "sync_portfolio": True,
    })


with TestClient(app):
    a, b, other = member("alice"), member("alice"), member("bob")
    assert a.cookies["tz_workspace_session"] != b.cookies["tz_workspace_session"]
    for path in ("portfolio", "watchlist"):
        for left, right in (("600036", "600036"), ("600519.SH", "SH600519")):
            responses = race(lambda: create(a, path, left), lambda: create(b, path, right), at_db_lock=True)
            assert sorted(r.status_code for r in responses) == [200, 400], [r.text for r in responses]
            assert "已" in next(r.json()["detail"] for r in responses if r.status_code == 400)
            assert create(other, path, left).status_code == 200

    responses = race(lambda: buy(a, "600900", 2, 10), lambda: buy(b, "600900.SH", 3, 20))
    assert all(r.status_code == 200 for r in responses)
    assert len({r.json()["id"] for r in responses}) == 2
    key = str(uuid4())
    responses = race(lambda: buy(a, "sh600900", 1, 8, key), lambda: buy(b, "600900.SH", 1, 8, key))
    assert responses[0].json() == responses[1].json()
    assert responses[0].status_code == 200

    def csv(client, code):
        return client.post("/api/portfolio/import", files={
            "file": ("holdings.csv", f"type,code,name\nstock,{code},CSV\nstock,600010,第二行\n", "text/csv"),
        })

    responses = race(lambda: csv(a, "600016.SH"), lambda: buy(b, "600016", 4, 12))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    responses = race(lambda: create(a, "portfolio", "SH600028"), lambda: csv(b, "600028"))
    assert responses[0].status_code in {200, 400} and responses[1].status_code == 200
    responses = race(lambda: create(a, "portfolio", "SH600050"), lambda: buy(b, "600050.SH", 5, 11))
    assert responses[0].status_code in {200, 400} and responses[1].status_code == 200

    schema = workspace_schema(a.cookies["tz_workspace_session"].split(".")[0])
    def inject_external_insert(code):
        inserted = False
        def before_insert(_conn, _cursor, statement, parameters, *_args):
            nonlocal inserted
            if not inserted and "INSERT INTO" in statement and ".holdings" in statement and parameters.get("code") == code:
                inserted = True
                with engine.begin() as outside:
                    outside.execute(text(f"INSERT INTO {schema}.holdings (type, code, shares, cost_price) "
                                         "VALUES ('stock', :code, 2, 10)"), {"code": code})
        # The hook stays registered until the one matching write is seen.
        event.listen(engine, "before_cursor_execute", before_insert)
        return before_insert

    # An external writer ignores the app's advisory lock. Use a one-time hook to
    # exercise the unique-violation path after the app's existence check.
    insert_hook = inject_external_insert("sh600111")
    failed = a.post("/api/portfolio/import", files={
        "file": ("holdings.csv", "type,code,shares,cost_price\nstock,600100,1,10\nstock,600111,1,10\n", "text/csv"),
    })
    event.remove(engine, "before_cursor_execute", insert_hook)
    assert failed.status_code == 409, failed.text
    insert_hook = inject_external_insert("sh600222")
    retried = buy(a, "600222", 3, 20)
    event.remove(engine, "before_cursor_execute", insert_hook)
    assert retried.status_code == 200, retried.text
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT code, count(*) FROM {schema}.holdings GROUP BY code HAVING count(*) > 1")).all() == []
        assert conn.execute(text(f"SELECT code, count(*) FROM {schema}.watchlist GROUP BY code HAVING count(*) > 1")).all() == []
        actual = dict((code, (shares, cost)) for code, shares, cost in conn.execute(
            text(f"SELECT code, shares, cost_price FROM {schema}.holdings")))
        assert actual["sh600900"] == (6, 14.6667)
        assert actual["sh600016"] == (4, 12)
        assert actual["sh600050"] == (5, 11)
        assert "sh600010" in actual and "sh600100" not in actual
        assert actual["sh600111"] == (2, 10) and actual["sh600222"] == (5, 16)
        assert conn.scalar(text(f"SELECT count(*) FROM {schema}.transactions WHERE code = 'sh600900'")) == 3
print("PASS PostgreSQL concurrent assets, aliases, workspace isolation, trades, idempotency and CSV crossing")
