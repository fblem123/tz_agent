#!/usr/bin/env bash
# Takes the disposable PostgreSQL container created by run.sh.
set -euo pipefail
pg=$1
python_bin=$2
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
umask 077
docker exec "$pg" createdb -U postgres backup_source
docker exec -i "$pg" psql -v ON_ERROR_STOP=1 -U postgres -d backup_source <<'SQL'
CREATE TABLE fixture (id int PRIMARY KEY, value numeric);
INSERT INTO fixture VALUES (1, 22.5);
SQL
docker exec "$pg" pg_dump -Fc -U postgres -d backup_source > "$work/source.dump"
"$python_bin" - "$work" <<'PY'
from pathlib import Path
import sqlite3, sys
root = Path(sys.argv[1])
with sqlite3.connect(root / "fixture.db") as db:
    db.execute("CREATE TABLE holdings (id int, value real)")
    db.execute("INSERT INTO holdings VALUES (1, 22.5)")

PY
"$python_bin" scripts/verify_backup.py create "$work/bundle" --sqlite "$work/fixture.db" --pg-dump ledger "$work/source.dump"
"$python_bin" scripts/verify_backup.py verify "$work/bundle"
"$python_bin" scripts/verify_backup.py restore-files "$work/bundle" "$work/restored"
docker exec "$pg" createdb -U postgres backup_target
docker exec -i "$pg" pg_restore --exit-on-error --no-owner --no-privileges -U postgres -d backup_target < "$work/bundle/postgres-ledger.dump"
test "$(docker exec "$pg" psql -U postgres -d backup_target -Atc "SELECT value FROM fixture;")" = 22.5
"$python_bin" - "$work/restored/investment.db" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    assert db.execute("SELECT value FROM holdings").fetchall() == [(22.5,)]
PY
printf x >> "$work/bundle/postgres-ledger.dump"
if "$python_bin" scripts/verify_backup.py verify "$work/bundle"; then
  printf 'Tampered backup was accepted\n' >&2
  exit 1
fi
echo 'PostgreSQL and SQLite backup restore and tamper rejection passed'
