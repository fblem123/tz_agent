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
CREATE EXTENSION vector;
CREATE TABLE fixture (id uuid PRIMARY KEY, embedding vector(3));
CREATE TABLE fixture_reports (id int PRIMARY KEY, status text);
INSERT INTO fixture VALUES ('aed34b37-05bd-4b54-8697-9a2899a8ade1', '[1,0,0]');
INSERT INTO fixture_reports VALUES (1, 'succeeded');
SQL
docker exec "$pg" pg_dump -Fc -U postgres -d backup_source > "$work/source.dump"
"$python_bin" - "$work" <<'PY'
from pathlib import Path
import sqlite3, sys
from pypdf import PdfWriter
root = Path(sys.argv[1])
(root / "pdf").mkdir()
with sqlite3.connect(root / "fixture.db") as db:
    db.execute("CREATE TABLE holdings (id int, value real)")
    db.execute("INSERT INTO holdings VALUES (1, 22.5)")
pdf = PdfWriter()
pdf.add_blank_page(500, 500)
pdf.write(root / "pdf/aed34b3705bd4b5486979a2899a8ade1.pdf")
PY
"$python_bin" scripts/verify_backup.py create "$work/bundle" --sqlite "$work/fixture.db" --pdf-dir "$work/pdf" --pg-dump research "$work/source.dump"
"$python_bin" scripts/verify_backup.py verify "$work/bundle"
"$python_bin" scripts/verify_backup.py restore-files "$work/bundle" "$work/restored"
docker exec "$pg" createdb -U postgres backup_target
docker exec -i "$pg" pg_restore --exit-on-error --no-owner --no-privileges -U postgres -d backup_target < "$work/bundle/postgres-research.dump"
test "$(docker exec "$pg" psql -U postgres -d backup_target -Atc "SELECT embedding <=> '[1,0,0]' FROM fixture;")" = 0
test "$(docker exec "$pg" psql -U postgres -d backup_target -Atc "SELECT status FROM fixture_reports;")" = succeeded
cmp "$work/pdf/aed34b3705bd4b5486979a2899a8ade1.pdf" "$work/restored/research-pdf/aed34b3705bd4b5486979a2899a8ade1.pdf"
"$python_bin" - "$work/restored/investment.db" <<'PY'
import sqlite3, sys
with sqlite3.connect(sys.argv[1]) as db:
    assert db.execute("SELECT value FROM holdings").fetchall() == [(22.5,)]
PY
printf x >> "$work/bundle/postgres-research.dump"
if "$python_bin" scripts/verify_backup.py verify "$work/bundle"; then
  printf 'Tampered backup was accepted\n' >&2
  exit 1
fi
echo 'Backup restore, vector search, SQLite/PDF comparison and tamper rejection passed'
