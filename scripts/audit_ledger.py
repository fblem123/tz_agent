#!/usr/bin/env python3
"""Read-only account audit. Outputs counts only, never account or instrument details."""
import argparse
import json
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from shared.assets.types import AssetType  # noqa: E402
from shared.assets.codes import normalize_asset_code  # noqa: E402
from features.transactions.rules import TradeAction  # noqa: E402

COLUMNS = {
    "holdings": "type,code,shares,holding_amount",
    "transactions": "type,code,action,shares,amount,price,fee,date,sync_portfolio",
    "watchlist": "type,code",
}
SUPPORTED = {kind.value for kind in AssetType}
ACTIONS = {action.value for action in TradeAction}


def sqlite_rows(path):
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {table: [dict(row) for row in conn.execute(f"SELECT {columns} FROM {table}")]
                for table, columns in COLUMNS.items() if table in tables}


def postgres_rows(container, database):
    queries = [
        f"'{table}', COALESCE((SELECT json_agg(r) FROM (SELECT {columns} FROM public.{table}) AS r), '[]')"
        for table, columns in COLUMNS.items()
    ]
    sql = f"SELECT json_build_object({', '.join(queries)});"
    result = subprocess.run([
        "docker", "exec", "-u", "postgres", "-e", "PGOPTIONS=-c default_transaction_read_only=on",
        container, "psql", "-XAt", "-d", database, "-v", "ON_ERROR_STOP=1", "-c", sql,
    ], check=True, capture_output=True, text=True)
    return json.loads(result.stdout, parse_float=Decimal)


def key(row):
    return row["type"], normalize_asset_code(row["type"], row["code"])


def decimal(value):
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def audit(tables):
    result = {
        "row_counts": {name: len(rows) for name, rows in tables.items()},
        "unsupported_types": {name: sum(row["type"] not in SUPPORTED for row in rows) for name, rows in tables.items()},
    }
    holdings = tables.get("holdings", [])
    transactions = tables.get("transactions", [])
    valid_transactions = [row for row in transactions if row["type"] in SUPPORTED]
    result["unsupported_actions"] = sum(row["action"] not in ACTIONS for row in transactions)
    positions = Counter(key(row) for row in holdings if row["type"] in SUPPORTED)
    result["duplicate_position_groups"] = sum(count > 1 for count in positions.values())
    duplicates = Counter(
        (*key(row), row["date"], row["action"], *(decimal(row[field]) for field in ("shares", "amount", "price", "fee")))
        for row in valid_transactions
    )
    result["duplicate_trade_candidate_groups"] = sum(count > 1 for count in duplicates.values())
    result["duplicate_trade_candidate_rows"] = sum(count for count in duplicates.values() if count > 1)
    observed = {}
    for row in holdings:
        if row["type"] in SUPPORTED:
            observed[key(row)] = decimal(row["shares"] if row["type"] == "stock" else row["holding_amount"])
    net = defaultdict(Decimal)
    incomplete = set()
    for row in valid_transactions:
        if not row["sync_portfolio"]:
            continue
        asset = key(row)
        action = row["action"]
        if action == "dividend":
            continue
        quantity = decimal(row["shares"] if row["type"] == "stock" else row["amount"])
        if action not in {"buy", "sell"} or quantity is None or quantity <= 0:
            incomplete.add(asset)
            continue
        if action == "buy" and row["type"] == "fund":
            quantity = max(Decimal(0), quantity - (decimal(row["fee"]) or Decimal(0)))
        net[asset] += quantity if action == "buy" else -quantity
    result["positions_without_computable_synced_movements"] = len(observed.keys() - net.keys())
    result["synced_positions_with_missing_or_invalid_fields"] = len(incomplete)
    result["positions_with_unexplained_quantity_difference"] = sum(
        abs((observed.get(asset, Decimal(0))) - quantity) > Decimal("0.0001")
        for asset, quantity in net.items()
        if asset not in incomplete and positions[asset] <= 1 and observed.get(asset, Decimal(0)) is not None
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sqlite", type=Path)
    source.add_argument("--pg-container")
    parser.add_argument("--database")
    args = parser.parse_args()
    if args.pg_container and not args.database:
        parser.error("--database is required with --pg-container")
    tables = sqlite_rows(args.sqlite) if args.sqlite else postgres_rows(args.pg_container, args.database)
    print(json.dumps(audit(tables), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
