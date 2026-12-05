"""Canonical asset writes and transaction locks shared with the trade ledger."""
from contextlib import contextmanager

from shared.errors import ApplicationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from database import workspace_id
from shared.assets.codes import classify_asset_code


def require_code(kind, supplied, *, detail="证券或基金代码无效，或无法确定市场。"):
    canonical, _ = classify_asset_code(kind, supplied)
    if canonical is None:
        raise ApplicationError(422, detail)
    return canonical


def lock_asset(db, kind, code):
    kind = getattr(kind, "value", kind)
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:asset, 0))"),
                   {"asset": f"investment-trade:{workspace_id.get() or 'legacy'}:{kind}:{code}"})


def is_asset_conflict(exc, table):
    diag = getattr(exc.orig, "diag", None)
    return (
        getattr(exc.orig, "sqlstate", None) == "23505"
        and getattr(diag, "table_name", None) == table
        and getattr(diag, "constraint_name", None) in {f"uq_{table}_type_code", f"uq_{table}_account_type_code"}
    ) or (
        getattr(exc.orig, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
        and str(exc.orig) == f"UNIQUE constraint failed: {table}.type, {table}.code"
    )


@contextmanager
def write_assets(db, table, conflict_status, message):
    try:
        with db.begin():
            if db.get_bind().dialect.name == "sqlite":
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield
    except IntegrityError as exc:
        if not is_asset_conflict(exc, table):
            raise
        raise ApplicationError(conflict_status, message) from None
