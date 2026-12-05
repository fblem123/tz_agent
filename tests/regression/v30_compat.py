"""Verify v30 rollback startup and read compatibility against a v32-migrated database."""
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def extract_v30_backend(target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    archive = subprocess.check_output(["git", "archive", "v30", "backend"], cwd=str(REPO_ROOT))
    tar_path = target_dir / "v30-backend.tar"
    tar_path.write_bytes(archive)
    with tarfile.open(tar_path) as tf:
        tf.extractall(target_dir, filter="data")
    return target_dir / "backend"


def seed_v32_database(db_url: str, *, workspace_isolation: bool = False, workspace_identity: str = ""):
    """Initialize and populate every table using the current v32 codebase."""
    env = os.environ.copy()
    env.update({
        "DATABASE_URL": db_url,
        "WORKSPACE_ISOLATION": "true" if workspace_isolation else "false",
        "MARKET_READ_MODE": "legacy",
        "RAG_EMBEDDING_DIR": "",
        "PYTHONPATH": str(BACKEND_DIR),
    })
    script = r"""
import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient

import database
import models
from main import app

today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
yesterday = today - timedelta(days=1)

workspace_identity = os.environ.get("V30_TEST_WORKSPACE_ID", "")
if database.WORKSPACE_ISOLATION:
    database.init_db()
    database.initialize_workspace(workspace_identity)
    token = database.workspace_id.set(workspace_identity)
else:
    token = None

stock_quote = {
    "sh600036": {
        "code": "sh600036", "name": "兼容验收银行", "price": 12.0, "prev_close": 11.0,
        "change": 1.0, "change_pct": 9.09, "quote_time": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d%H%M%S"),
        "source": "compat-fixture",
    }
}
fund_quote = {
    "000001": {
        "code": "000001", "name": "兼容验收基金", "nav": 1.1, "est_nav": 1.1,
        "nav_date": today.isoformat(), "previous_nav": 1.0, "previous_nav_date": yesterday.isoformat(),
        "source": "compat-fixture",
    }
}

try:
    with (
        patch("features.portfolio.service.fetch_stocks", new=AsyncMock(return_value=stock_quote)),
        patch("features.portfolio.service.fetch_funds", new=AsyncMock(return_value=fund_quote)),
        TestClient(app) as client,
    ):
        if database.WORKSPACE_ISOLATION:
            # Populate workspace tables directly via ORM/service under schema_translate_map
            with database.workspace_session() as db:
                db.add(models.Holding(type="stock", code="sh600036", name="兼容验收银行", shares=100, cost_price=10.0, buy_date=yesterday.isoformat()))
                db.add(models.Holding(type="fund", code="000001", name="兼容验收基金", holding_amount=110.0, yield_rate=5.0))
                db.add(models.WatchItem(type="stock", code="sh600036", name="兼容验收银行"))
                db.add(models.StrategyPreset(name="兼容预设", settings='{"pe_max": 15}'))
                db.add(models.TradeLedgerEvent(
                    transaction_id=1, operation="apply", type="stock", code="sh600036",
                    segment="seg-1", before={}, after={"shares": 100}, realized_profit="0",
                ))
                db.commit()
        else:
            r = client.post("/api/portfolio", json={
                "type": "stock", "code": "600036", "name": "兼容验收银行",
                "shares": 100, "cost_price": 10.0, "buy_date": yesterday.isoformat(),
            })
            assert r.status_code == 200, r.text
            stock_id = r.json()["id"]

            r = client.post("/api/portfolio", json={
                "type": "fund", "code": "000001", "name": "兼容验收基金",
                "holding_amount": 110.0, "yield_rate": 5.0,
            })
            assert r.status_code == 200, r.text
            fund_id = r.json()["id"]

            r = client.post("/api/transactions", json={
                "type": "stock", "code": "600036", "name": "兼容验收银行",
                "action": "buy", "date": today.isoformat(), "shares": 50, "price": 11.0,
                "sync_portfolio": True,
            }, headers={"Idempotency-Key": "11111111-1111-4111-8111-111111111111"})
            assert r.status_code == 200, r.text
            tx_id = r.json()["id"]

            r = client.post(f"/api/transactions/{tx_id}/reversal", json={"reason": "v32 撤销写入事件表"},
                            headers={"Idempotency-Key": "22222222-2222-4222-8222-222222222222"})
            assert r.status_code == 200, r.text

            r = client.put(f"/api/portfolio/{stock_id}/stock-day", json={
                "trade_date": today.isoformat(), "opening_shares": 100, "confirmed": True,
            })
            assert r.status_code == 200, r.text

            r = client.put(f"/api/portfolio/{fund_id}/fund-period", json={
                "basis": "closing_amount", "amount": 110.0, "confirmed": True,
                "nav_date": today.isoformat(), "previous_nav_date": yesterday.isoformat(),
            })
            assert r.status_code == 200, r.text

            r = client.post("/api/watchlist", json={"type": "stock", "code": "600036", "name": "兼容验收银行"})
            assert r.status_code == 200, r.text

            r = client.post("/api/strategy/presets", json={"name": "兼容预设", "settings": {"pe_max": 15}})
            assert r.status_code == 200, r.text

            with database.workspace_session() as db:
                assert db.query(models.TradeLedgerEvent).count() == 2
finally:
    if token is not None:
        database.workspace_id.reset(token)
    database.engine.dispose()
"""
    if workspace_identity:
        env["V30_TEST_WORKSPACE_ID"] = workspace_identity
    subprocess.run([sys.executable, "-c", script], env=env, check=True)


def verify_v30_boots_and_reads(v30_backend: Path, db_url: str, *, workspace_isolation: bool = False, workspace_identity: str = ""):
    """Boot the literal v30 backend against the v32-migrated DB and verify schema + read compatibility."""
    env = os.environ.copy()
    env.update({
        "DATABASE_URL": db_url,
        "WORKSPACE_ISOLATION": "true" if workspace_isolation else "false",
        "MARKET_READ_MODE": "legacy",
        "RAG_EMBEDDING_DIR": "",
        "PYTHONPATH": str(v30_backend),
    })
    if workspace_identity:
        env["V30_TEST_WORKSPACE_ID"] = workspace_identity
    script = r"""
import json
import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient

import database
import models
from main import app

today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
yesterday = today - timedelta(days=1)

# 1. Run v30 init_db() against the v32-migrated DB (must succeed without error)
database.init_db()

# 2. Export v30 table/column signatures for DDL backward-compatibility assertion
v30_schema = {
    table.name: {
        col.name: {"type": str(col.type), "nullable": col.nullable, "primary_key": col.primary_key}
        for col in table.columns
    }
    for table in database.Base.metadata.sorted_tables
}

stock_quote = {
    "sh600036": {
        "code": "sh600036", "name": "兼容验收银行", "price": 12.0, "prev_close": 11.0,
        "change": 1.0, "change_pct": 9.09, "quote_time": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d%H%M%S"),
        "source": "compat-fixture",
    }
}
fund_quote = {
    "000001": {
        "code": "000001", "name": "兼容验收基金", "nav": 1.1, "est_nav": 1.1,
        "nav_date": today.isoformat(), "previous_nav": 1.0, "previous_nav_date": yesterday.isoformat(),
        "source": "compat-fixture",
    }
}

if database.WORKSPACE_ISOLATION:
    workspace_identity = os.environ["V30_TEST_WORKSPACE_ID"]
    token = database.workspace_id.set(workspace_identity)
    try:
        with database.workspace_session() as db:
            holdings = db.query(models.Holding).all()
            assert len(holdings) == 2, holdings
            assert db.query(models.WatchItem).count() == 1
            assert db.query(models.StrategyPreset).count() == 1
    finally:
        database.workspace_id.reset(token)
else:
    with (
        patch("features.portfolio.service.fetch_stocks", new=AsyncMock(return_value=stock_quote)),
        patch("features.portfolio.service.fetch_funds", new=AsyncMock(return_value=fund_quote)),
        TestClient(app) as client,
    ):
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 200
        portfolio = client.get("/api/portfolio")
        assert portfolio.status_code == 200, portfolio.text
        holdings = {row["code"]: row for row in portfolio.json()["holdings"]}
        assert set(holdings) == {"sh600036", "000001"}, holdings
        assert holdings["sh600036"]["shares"] == 100
        # v30 does not read v32's trade_ledger_events; because a same-day synced buy was reversed in v32,
        # v30 sees opening_shares(100) + same_day_buy(50) != current_shares(100) and safely returns None
        # instead of crashing or fabricating a number!
        assert holdings["sh600036"]["day_profit"] is None, holdings["sh600036"]
        assert holdings["000001"]["day_profit"] == 10.0, holdings["000001"]

        txs = client.get("/api/transactions")
        assert txs.status_code == 200 and len(txs.json()) == 1, txs.text
        watch = client.get("/api/watchlist")
        assert watch.status_code == 200 and len(watch.json()) == 1, watch.text
        presets = client.get("/api/strategy/presets")
        assert presets.status_code == 200 and len(presets.json()) == 1, presets.text

database.engine.dispose()
print(json.dumps(v30_schema))
"""
    output = subprocess.check_output([sys.executable, "-c", script], env=env, text=True)
    return json.loads(output.strip().splitlines()[-1])


def verify_ddl_backward_compatible(v30_schema: dict):
    """Ensure every v30 table and column remains intact and type/nullability-compatible in v32."""
    import database
    import models  # noqa: F401

    v32_schema = {
        table.name: {
            col.name: {"type": str(col.type), "nullable": col.nullable, "primary_key": col.primary_key}
            for col in table.columns
        }
        for table in database.Base.metadata.sorted_tables
    }
    added_tables = sorted(set(v32_schema) - set(v30_schema))
    removed_tables = sorted(set(v30_schema) - set(v32_schema))
    assert not removed_tables, f"v32 removed v30 tables: {removed_tables}"
    for table, v30_cols in v30_schema.items():
        v32_cols = v32_schema[table]
        missing = sorted(set(v30_cols) - set(v32_cols))
        assert not missing, f"v32 removed columns from {table}: {missing}"
        for col, spec in v30_cols.items():
            assert v32_cols[col] == spec, f"Incompatible column change on {table}.{col}: v30={spec} vs v32={v32_cols[col]}"
        new_cols = set(v32_cols) - set(v30_cols)
        for col in new_cols:
            assert v32_cols[col]["nullable"], f"New non-nullable column on {table}.{col} breaks v30 inserts"
    assert added_tables == ["trade_ledger_events"], f"Unexpected schema additions: {added_tables}"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        v30_backend = extract_v30_backend(tmp_path / "v30")

        # Always run against disposable SQLite DB
        sqlite_url = f"sqlite:///{(tmp_path / 'v32_to_v30.db').as_posix()}"
        seed_v32_database(sqlite_url)
        v30_schema = verify_v30_boots_and_reads(v30_backend, sqlite_url)
        verify_ddl_backward_compatible(v30_schema)

        # Optional live PostgreSQL multi-tenant workspace rollback check when V30_COMPAT_PG_URL is provided
        pg_url = os.getenv("V30_COMPAT_PG_URL", "").strip()
        if pg_url:
            identity = "a" * 64
            seed_v32_database(pg_url, workspace_isolation=True, workspace_identity=identity)
            verify_v30_boots_and_reads(v30_backend, pg_url, workspace_isolation=True, workspace_identity=identity)
            print("PASS v30 rollback compatibility on SQLite, PostgreSQL workspace schema, and DDL audit")
        else:
            print("PASS v30 rollback startup/read compatibility on v32-migrated database and additive-only DDL audit")


if __name__ == "__main__":
    main()
