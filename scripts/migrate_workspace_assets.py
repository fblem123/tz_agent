#!/usr/bin/env python3
"""Verify a reviewed snapshot and install canonical workspace asset constraints."""
import argparse
import json
import re
import subprocess
from pathlib import Path

from audit_workspace_assets import classify_asset_code

WORKSPACE = re.compile(r"workspace_[a-f0-9]{48}")
TABLES = {"holdings", "watchlist", "transactions"}
ASSET_TABLES = ("holdings", "watchlist")
CANONICAL = """(type = 'stock' AND code ~ '^(sh|sz|bj)[0-9]{6}$')
                OR (type = 'fund' AND code ~ '^[0-9]{6}$')"""


def plan_sql(report):
    digests = report["schema_table_digests"]
    workspaces = report["workspaces"]
    schemas = sorted(schema for schema in digests if WORKSPACE.fullmatch(schema))
    if not schemas or any(schema != "public" and schema not in schemas for schema in digests):
        raise ValueError("Unexpected or missing workspace schemas")
    tables = []
    for schema, entries in sorted(digests.items()):
        if set(entries) != TABLES:
            raise ValueError(f"Incomplete asset tables for {schema}")
        for table, digest in sorted(entries.items()):
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{32}", digest):
                raise ValueError("Missing or invalid table digest")
            tables.append((schema, table, digest))

    sql = ["BEGIN;", "SET LOCAL lock_timeout = '5s';", "SET LOCAL statement_timeout = '60s';"]
    sql.extend(f"LOCK TABLE {schema}.{table} IN ACCESS EXCLUSIVE MODE;" for schema, table, _ in tables)
    expected = ", ".join(f"'{schema}'" for schema in schemas)
    sql.append(f"""DO $verify$ BEGIN
        IF ARRAY(SELECT nspname::text FROM pg_namespace
                 WHERE nspname ~ '^workspace_[0-9a-f]{{48}}$' ORDER BY nspname) <> ARRAY[{expected}] THEN
            RAISE EXCEPTION 'Workspace list changed after audit';
        END IF;
    END $verify$;""")
    for schema, table, digest in tables:
        sql.append(f"""DO $verify$ BEGIN
            IF (SELECT md5(coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.id)::text, '[]'))
                FROM {schema}.{table} r) <> '{digest}' THEN
                RAISE EXCEPTION 'Snapshot changed for {schema}.{table}';
            END IF;
        END $verify$;""")

    for schema in schemas:
        batch = workspaces[schema]
        if batch["duplicate_groups"] or batch["invalid_exact_groups"]:
            raise ValueError("Duplicate workspace records still require approved remediation")
        for table in ASSET_TABLES:
            for row in batch["rows"][table]:
                code, problem = classify_asset_code(row["type"], row["raw_code"])
                if problem or code != row["canonical_code"]:
                    raise ValueError("Unresolved workspace asset anomaly")
                if row["raw_code"] != code:
                    if type(row["id"]) is not int:
                        raise ValueError("Invalid row id")
                    sql.append(f"UPDATE {schema}.{table} SET code = '{code}' WHERE id = {row['id']};")
            sql.extend(constraints_sql(schema, table))
    return "\n".join(sql + ["COMMIT;"]) + "\n"


def constraints_sql(schema, table):
    relation = f"{schema}.{table}"
    return [
        f"ALTER TABLE {relation} ALTER COLUMN type SET NOT NULL, ALTER COLUMN code SET NOT NULL;",
        f"""DO $constraints$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = '{relation}'::regclass
                           AND conname = 'uq_{table}_type_code') THEN
                ALTER TABLE {relation} ADD CONSTRAINT uq_{table}_type_code UNIQUE (type, code);
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = '{relation}'::regclass
                           AND conname = 'ck_{table}_canonical_code') THEN
                ALTER TABLE {relation} ADD CONSTRAINT ck_{table}_canonical_code CHECK ({CANONICAL});
            END IF;
        END $constraints$;""",
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-container", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    sql = plan_sql(json.loads(args.audit.read_text()))
    subprocess.run(["docker", "exec", "-i", "-u", "postgres", args.pg_container,
                    "psql", "-Xq", "-d", args.database, "-v", "ON_ERROR_STOP=1"],
                   input=sql, check=True, text=True)


if __name__ == "__main__":
    main()
