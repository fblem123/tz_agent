from contextlib import contextmanager
from datetime import date

from shared.errors import ApplicationError
from sqlalchemy import or_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from models import Transaction, TransactionRequest


@contextmanager
def write_transaction(db: Session):
    try:
        with db.begin():
            if db.get_bind().dialect.name == "sqlite":
                # Acquire the writer slot before reading either the ledger or holdings.
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield
    except OperationalError as exc:
        if (getattr(exc.orig, "sqlite_errorname", "") or "").startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
            raise ApplicationError(409, "账本正在更新，请稍后重试。") from None
        raise


def lock_transaction(db, tid):
    transaction = db.query(Transaction).filter(Transaction.id == tid).with_for_update().first()
    if not transaction:
        raise ApplicationError(404, "记录不存在")
    return transaction

def claim_request(db, key, fingerprint):
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    # The unique key serializes duplicate requests across workers and processes.
    claimed = db.execute(
        insert(TransactionRequest)
        .values(account_id=key[0], request_id=key[1], fingerprint=fingerprint)
        .on_conflict_do_nothing(index_elements=["account_id", "request_id"])
        .returning(TransactionRequest.request_id)
    ).scalar_one_or_none()
    entry = db.get(TransactionRequest, key)
    return claimed, entry


def add_trade(db, values, synced):
    row = Transaction(**values, sync_portfolio=synced)
    db.add(row)
    db.flush()
    return row


def remove(db, row):
    db.delete(row)


def flush(db):
    db.flush()


def list_rows(db, type, action, keyword, start_date, end_date):
    q = db.query(Transaction)
    if type and isinstance(type, str):
        q = q.filter(Transaction.type == type)
    if action and isinstance(action, str):
        q = q.filter(Transaction.action == action)
    if keyword and isinstance(keyword, str) and keyword.strip():
        kw = f"%{keyword.strip()}%"
        q = q.filter(or_(Transaction.code.ilike(kw), Transaction.name.ilike(kw)))
    if start_date and isinstance(start_date, str):
        try:
            q = q.filter(Transaction.date >= date.fromisoformat(start_date))
        except ValueError:
            pass
    if end_date and isinstance(end_date, str):
        try:
            q = q.filter(Transaction.date <= date.fromisoformat(end_date))
        except ValueError:
            pass
    return q.order_by(Transaction.date.desc(), Transaction.id.desc()).all()
