#!/usr/bin/env python3
"""Export a private, read-only PostgreSQL audit of workspace and legacy assets."""
import argparse
import json
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from shared.assets.codes import classify_asset_code  # noqa: E402

SQL = r"""
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '30s';
SET LOCAL lock_timeout = '3s';
SELECT json_build_object('snapshot_at', transaction_timestamp());
SELECT format(
    'SELECT json_build_object(''schema'', %L, ''table'', %L, ''rows'',
        coalesce(json_agg(to_jsonb(r) - ''notes'' ORDER BY r.id), ''[]''),
        ''digest'', md5(coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.id)::text, ''[]''))) FROM %I.%I r',
    n.nspname, c.relname, n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND (n.nspname = 'public' OR n.nspname ~ '^workspace_[0-9a-f]{48}$')
  AND c.relname IN ('holdings', 'watchlist', 'transactions')
ORDER BY n.nspname, c.relname
\gexec
COMMIT;
"""


def number(value):
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def scope(schema, row):
    if schema != "public":
        return schema
    account = row.get("account_id")
    return f"legacy:account:{account}" if account is not None else "legacy:unassigned"


def enrich(table, row):
    raw = row["code"]
    canonical, problem = classify_asset_code(row["type"], raw)
    issues = [problem] if problem else []
    kind = row["type"]
    required = ()
    if table == "holdings":
        required = {"stock": ("shares", "cost_price"), "fund": ("holding_amount", "yield_rate")}.get(kind, ())
    if table == "transactions":
        action = row["action"]
        if action not in {"buy", "sell", "dividend"}:
            issues.append("invalid_action")
        elif kind == "fund" or action == "dividend":
            required = ("amount",)
        elif kind == "stock":
            required = ("shares", "price")
    for field in required:
        value = number(row.get(field))
        if value is None:
            issues.append(f"{'missing' if row.get(field) is None else 'invalid'}:{field}")
        elif ((field != "yield_rate" and value < 0) or (field == "yield_rate" and value <= -100)
              or (table == "transactions" and value == 0)):
            issues.append(f"invalid:{field}")
    for field in ("holding_amount", "yield_rate", "shares", "cost_price", "amount", "price", "fee"):
        if field not in required and row.get(field) is not None:
            value = number(row[field])
            if value is None or (field != "yield_rate" and value < 0):
                issues.append(f"invalid:{field}")
    return {**row, "raw_code": raw, "canonical_code": canonical,
            "created_at": row.get("created_at", row.get("added_at")), "issues": issues}


def metrics(kind, rows):
    quantity = []
    cost = []
    for row in rows:
        if kind == "stock":
            qty, price = number(row.get("shares")), number(row.get("cost_price"))
            basis = qty * price if qty is not None and price is not None and min(qty, price) >= 0 else None
        else:
            qty, rate = number(row.get("holding_amount")), number(row.get("yield_rate"))
            basis = qty / (1 + rate / 100) if qty is not None and qty >= 0 and rate is not None and rate > -100 else None
        quantity.append(qty if qty is not None and qty >= 0 else None)
        cost.append(basis)
    return {"asset_measure": "shares" if kind == "stock" else "book_amount_cny",
            "assets": sum(quantity) if None not in quantity else None,
            "cost_cny": sum(cost) if None not in cost else None,
            "missing_assets": quantity.count(None), "missing_cost": cost.count(None),
            "stock_market_value_cny": None}


def reconcile(kind, rows, trades):
    synced = [trade for trade in trades if trade["sync_portfolio"] == 1]
    net = Decimal(0)
    movement_count = 0
    incomplete = []
    for trade in synced:
        action = trade["action"]
        if action == "dividend":
            continue
        quantity = number(trade.get("shares" if kind == "stock" else "amount"))
        fee = number(trade.get("fee"))
        if action not in {"buy", "sell"} or quantity is None or quantity <= 0 or (
            kind == "fund" and action == "buy" and trade.get("fee") is not None and (fee is None or fee < 0)
        ):
            incomplete.append(trade["id"])
            continue
        if action == "buy" and kind == "fund":
            quantity = max(Decimal(0), quantity - (fee or 0))
        net += quantity if action == "buy" else -quantity
        movement_count += 1
    observed = metrics(kind, rows)["assets"] if rows else None
    return {"linked_trade_ids": [trade["id"] for trade in trades],
            "synced_trade_ids": [trade["id"] for trade in synced],
            "incomplete_synced_trade_ids": incomplete,
            "observed_holding_assets": observed,
            "net_synced_movements_from_zero": net if movement_count and not incomplete else None,
            "observed_minus_net": observed - net if observed is not None and movement_count and not incomplete else None}


def same_valuation_time(decision, rows):
    times = decision.get("valuation_at_by_id")
    if not isinstance(times, dict) or set(times) != {str(row["id"]) for row in rows}:
        return False
    try:
        instants = [datetime.fromisoformat(value) for value in times.values()]
    except (TypeError, ValueError):
        return False
    return all(instant.utcoffset() is not None for instant in instants) and len(set(instants)) == 1


def holding_plan(kind, rows, keeper, before, decision):
    blocked = {"proposal": "manual_review_keep_all", "after_proposal": before}
    if decision is None:
        return {**blocked, "blocker": "independent_evidence_required"}
    if any(row["issues"] for row in rows):
        return {**blocked, "blocker": "invalid_or_missing_holding_fields"}
    if kind == "stock":
        dates = {row.get("buy_date") for row in rows}
        if None in dates or len(dates) != 1:
            return {**blocked, "blocker": "missing_or_mixed_buy_date"}
    classification = decision["classification"]
    if classification == "same_snapshot":
        fields = ("shares", "cost_price") if kind == "stock" else ("holding_amount", "yield_rate")
        if any(len({number(row.get(field)) for row in rows}) != 1 for field in fields):
            return {**blocked, "blocker": "conflicting_snapshot_fields"}
        return {"proposal": "keep_one_confirmed_snapshot", "after_proposal": metrics(kind, [keeper]),
                "proposed_fields": {field: keeper[field] for field in fields}}
    if kind == "fund" and not same_valuation_time(decision, rows):
        return {**blocked, "blocker": "same_fund_valuation_time_not_verified"}
    quantity, cost = before["assets"], before["cost_cny"]
    if quantity is None or cost is None or (kind == "stock" and quantity <= 0) or (kind == "fund" and cost <= 0):
        return {**blocked, "blocker": "invalid_merge_denominator_or_total"}

    if kind == "stock":
        derived = cost / quantity
        price = derived.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        fields = {"shares": quantity, "cost_price": price, "buy_date": keeper["buy_date"]}
    else:
        derived = (quantity / cost - 1) * 100
        rate = derived.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if rate <= -100:
            return {**blocked, "blocker": "invalid_rounded_fund_yield"}
        fields = {"holding_amount": quantity, "yield_rate": rate}
    after = metrics(kind, [fields])
    return {"proposal": "combine_confirmed_independent_lots", "proposed_fields": fields,
            "after_proposal": after, "unrounded_combined_cost_cny": cost,
            "unrounded_cost_price_or_yield_rate": derived,
            "valuation_at_by_id": decision.get("valuation_at_by_id") if kind == "fund" else None,
            "cost_rounding_delta_cny": after["cost_cny"] - cost}


def index_decisions(decisions):
    index = {}
    for decision in decisions:
        key = (decision["workspace"], decision["type"], decision["canonical_code"])
        if key in index or decision["classification"] not in {"same_snapshot", "independent_lots"}:
            raise ValueError("Duplicate group decision or invalid classification")
        ids = decision["member_ids"]
        evidence = decision.get("evidence")
        if (not isinstance(ids, list) or any(type(item) is not int for item in ids)
                or len(ids) < 2 or len(set(ids)) != len(ids)
                or not isinstance(evidence, str) or not evidence.strip()):
            raise ValueError("Each decision needs distinct member IDs and an independent evidence reference")
        index[key] = decision
    return index


def duplicate_group(table, kind, canonical, rows, trades, decision=None):
    ordered = sorted(rows, key=lambda row: (row["created_at"] is None, row["created_at"] or "", row["id"]))
    keeper = ordered[0]
    exact = defaultdict(list)
    for row in ordered:
        exact[row["raw_code"]].append(row["id"])
    before = None
    if decision is not None and set(decision["member_ids"]) != {row["id"] for row in rows}:
        raise ValueError("Holding group membership changed since classification")
    if table == "holdings":
        with localcontext() as context:
            context.prec = 700
            before = metrics(kind, rows)
            plan = holding_plan(kind, rows, keeper, before, decision)
            after = plan["after_proposal"]
            plan["change"] = {field: after[field] - before[field]
                              if after[field] is not None and before[field] is not None else None
                              for field in ("assets", "cost_cny")}
    else:
        name = next((row["name"] for row in ordered if (row.get("name") or "").strip()), None)
        plan = {"proposal": "keep_watchlist_primary", "proposed_fields": {
            "added_at": keeper.get("added_at"), "name": name,
        }, "after_proposal": None, "change": None}
    actionable = "blocker" not in plan
    return {
        "table": table, "type": kind, "canonical_code": canonical,
        "member_ids": [row["id"] for row in ordered], "proposed_keeper_id": keeper["id"],
        "exact_groups": [{"raw_code": raw, "ids": ids} for raw, ids in exact.items() if len(ids) > 1],
        "alias_collision": len(exact) > 1, "before": before,
        "proposed_archive_ids": [row["id"] for row in ordered[1:]] if actionable else [],
        "evidence_reference": decision["evidence"] if decision else None,
        "linked_trade_ids": [trade["id"] for trade in trades], **plan,
    }


def audit(snapshot, decisions=()):
    classifications = index_decisions(decisions)
    buckets = defaultdict(lambda: {table: [] for table in ("holdings", "watchlist", "transactions")})
    layouts = defaultdict(dict)
    digests = defaultdict(dict)
    for entry in snapshot[1:]:
        schema, table = entry["schema"], entry["table"]
        layouts[schema][table] = len(entry['rows'])
        digests[schema][table] = entry.get('digest')
        if schema != "public":
            buckets[schema]
        for row in entry["rows"]:
            buckets[scope(schema, row)][table].append(enrich(table, row))
    output = {}
    for workspace, tables in sorted(buckets.items()):
        by_asset = defaultdict(lambda: defaultdict(list))
        aliases = []
        anomalies = []
        invalid_exact = []
        for table, rows in tables.items():
            raw_groups = defaultdict(list)
            for row in rows:
                canonical = row["canonical_code"]
                if canonical is not None:
                    by_asset[(row["type"], canonical)][table].append(row)
                    if row["raw_code"] != canonical:
                        aliases.append({"table": table, "id": row["id"], "type": row["type"],
                                        "raw_code": row["raw_code"], "canonical_code": canonical})
                elif table != "transactions":
                    raw_groups[(row["type"], row["raw_code"])].append(row["id"])
                if row["issues"]:
                    anomalies.append({"table": table, "id": row["id"], "issues": row["issues"]})
            invalid_exact.extend({"table": table, "type": kind, "raw_code": raw, "ids": ids,
                                  "proposal": "manual_identification_keep_all", "proposed_keeper_id": None,
                                  "before": None, "after_proposal": None}
                                 for (kind, raw), ids in raw_groups.items() if len(ids) > 1)
        groups, checks = [], []
        for (kind, code), asset in sorted(by_asset.items()):
            trades = asset["transactions"]
            checks.append({"type": kind, "canonical_code": code, **reconcile(kind, asset["holdings"], trades)})
            for table in ("holdings", "watchlist"):
                if len(asset[table]) > 1:
                    decision = classifications.pop((workspace, kind, code), None) if table == "holdings" else None
                    groups.append(duplicate_group(table, kind, code, asset[table], trades, decision))
        output[workspace] = {"counts": {key: len(value) for key, value in tables.items()},
                             "rows": tables, "duplicate_groups": groups, "invalid_exact_groups": invalid_exact,
                             "alias_history": aliases, "anomalies": anomalies, "reconciliation": checks}
    if classifications:
        raise ValueError("Decisions reference missing or no longer duplicated holdings")
    return {**snapshot[0], "schema_table_counts": dict(layouts), "schema_table_digests": dict(digests),
            "workspaces": output,
            "method": {
                "identity": "workspace + type + canonical_code; public unassigned rows are never linked to an account",
                "market_value": "no market quotes used; stocks are reported in shares and funds in recorded CNY",
                "reconciliation": "synced movements are compared from zero, without an opening position or unrecorded/manual adjustments; differences are not proof of duplicates",
                "proposal": "oldest created_at then lowest id nominates a keeper; holding rules require independent evidence; no production mutations performed",
                "uniqueness": "private schemas: (type, code); shared account tables: (account_id, type, code); apply only after canonical validation and reviewed remediation, not to transactions",
            }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-container", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--decisions", type=Path, help="JSON list of independently verified holding classifications")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = subprocess.run(["docker", "exec", "-i", "-u", "postgres", args.pg_container,
                             "psql", "-XqAt", "-d", args.database, "-v", "ON_ERROR_STOP=1"],
                            input=SQL, check=True, capture_output=True, text=True)
    snapshot = [json.loads(line, parse_float=Decimal) for line in result.stdout.splitlines() if line.strip()]
    decisions = json.loads(args.decisions.read_text()) if args.decisions else ()
    report = audit(snapshot, decisions)
    args.output.touch(mode=0o600, exist_ok=False)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
    for name, data in report["workspaces"].items():
        print("legacy" if name.startswith("legacy:") else "workspace", data["counts"],
              "duplicate_groups", len(data["duplicate_groups"]), "anomalies", len(data["anomalies"]))


if __name__ == "__main__":
    main()
