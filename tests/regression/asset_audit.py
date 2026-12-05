"""Exercise the audit command against malformed and unreconciled legacy data."""
import json
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path


with tempfile.TemporaryDirectory() as tmp:
    db = Path(tmp) / "ledger.db"
    with closing(sqlite3.connect(db)) as conn:
        with conn:
            conn.executescript("""
                CREATE TABLE holdings (type, code, shares, holding_amount);
                CREATE TABLE transactions (type, code, action, shares, amount, price, fee, date, sync_portfolio);
                CREATE TABLE watchlist (type, code);
                INSERT INTO holdings VALUES ('stock', '600036', 12, NULL), ('fund', '000001', NULL, 50),
                                            ('unknown', 'invalid', NULL, NULL);
                INSERT INTO transactions VALUES ('stock','sh600036','buy',5,50,10,0,'2025-01-02',1),
                                                ('stock','600036.SH','buy',5,50,10,0,'2025-01-02',1),
                                                ('stock','sh600900','invalid','bad',NULL,NULL,0,'2025-01-02',1);
                INSERT INTO watchlist VALUES ('unknown', 'invalid');
            """)
    before = db.read_bytes()
    script = Path(__file__).resolve().parents[2] / "scripts" / "audit_ledger.py"
    data = json.loads(subprocess.check_output([sys.executable, str(script), "--sqlite", str(db)]))
    assert db.read_bytes() == before
    assert data["unsupported_types"] == {"holdings": 1, "transactions": 0, "watchlist": 1}
    assert data["unsupported_actions"] == 1
    assert data["duplicate_trade_candidate_groups"] == 1 and data["duplicate_trade_candidate_rows"] == 2
    assert data["positions_with_unexplained_quantity_difference"] == 1
    assert data["positions_without_computable_synced_movements"] == 1
    assert data["synced_positions_with_missing_or_invalid_fields"] == 1
print("PASS read-only ledger audit against synthetic legacy records")
