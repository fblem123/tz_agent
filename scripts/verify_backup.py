#!/usr/bin/env python3
"""Create/verify a file bundle around an operator-created PostgreSQL custom dump."""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

PDF_NAME = re.compile(r"[0-9a-f]{32}\.pdf")
DUMP_NAME = re.compile(r"postgres-[a-zA-Z0-9_-]+\.dump")


def checksum(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def sqlite_snapshot(source, dest):
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as live:
        with closing(sqlite3.connect(dest)) as target:
            live.backup(target)
    verify_sqlite(dest)


def verify_sqlite(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")


def verify_dump(path):
    with path.open("rb") as file:
        if file.read(5) != b"PGDMP":
            raise ValueError("Expected a pg_dump custom-format file")


def files_in(root):
    data = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Symlinks are forbidden in the backup bundle")
        if not path.is_dir() and path.name != "manifest.json":
            relative = path.relative_to(root).as_posix()
            if not (relative == "investment.db" or DUMP_NAME.fullmatch(relative) or
                    relative.startswith("pdf/") and PDF_NAME.fullmatch(relative[4:])):
                raise ValueError("Unexpected backup member")
            if not path.is_file():
                raise ValueError("Expected regular backup member")
            data[relative] = checksum(path)
    return data


def verify(root):
    manifest = root / "manifest.json"
    if manifest.is_symlink():
        raise ValueError("Backup manifest must be a regular file")
    expected = json.loads(manifest.read_text(encoding="utf-8"))
    actual = files_in(root)
    if expected != {"version": 1, "sha256": actual} or "investment.db" not in actual:
        raise ValueError("Backup manifest validation failed")
    verify_sqlite(root / "investment.db")
    for name in actual:
        if DUMP_NAME.fullmatch(name):
            verify_dump(root / name)
    return actual


def create(args):
    destination = args.destination
    if destination.exists():
        raise ValueError("Backup destination already exists")
    destination.mkdir(mode=0o700, parents=True)
    try:
        sqlite_snapshot(args.sqlite, destination / "investment.db")
        originals = destination / "pdf"
        originals.mkdir(mode=0o700)
        if args.pdf_dir:
            for path in args.pdf_dir.iterdir():
                if path.is_file() and not path.is_symlink() and PDF_NAME.fullmatch(path.name):
                    shutil.copyfile(path, originals / path.name)
        for name, raw in args.pg_dump:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or (destination / f"postgres-{name}.dump").exists():
                raise ValueError("Invalid or duplicate PostgreSQL dump name")
            source = Path(raw)
            verify_dump(source)
            shutil.copyfile(source, destination / f"postgres-{name}.dump")
        payload = {"version": 1, "sha256": files_in(destination)}
        (destination / "manifest.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        verify(destination)
    except BaseException:
        shutil.rmtree(destination)
        raise


def restore(root, destination):
    verify(root)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        with tempfile.TemporaryDirectory(dir=destination) as temporary:
            staged = Path(temporary)
            shutil.copyfile(root / "investment.db", staged / "investment.db")
            originals = root / "pdf"
            if originals.is_dir():
                shutil.copytree(originals, staged / "research-pdf")
            verify_sqlite(staged / "investment.db")
            for path in staged.iterdir():
                path.rename(destination / path.name)
    except BaseException:
        shutil.rmtree(destination)
        raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("create")
    make.add_argument("destination", type=Path)
    make.add_argument("--sqlite", type=Path, required=True)
    make.add_argument("--pdf-dir", type=Path)
    make.add_argument("--pg-dump", nargs=2, action="append", metavar=("NAME", "FILE"), default=[])
    check = commands.add_parser("verify")
    check.add_argument("bundle", type=Path)
    unpack = commands.add_parser("restore-files")
    unpack.add_argument("bundle", type=Path)
    unpack.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            create(args)
        elif args.command == "verify":
            verify(args.bundle)
        else:
            restore(args.bundle, args.destination)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Backup operation failed: {type(exc).__name__}\n")
    print("Backup operation passed")


if __name__ == "__main__":
    main()
