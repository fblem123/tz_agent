from contextlib import contextmanager
from datetime import date

from shared.errors import ApplicationError
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, load_only

from models import TradeLedgerEvent, Transaction, TransactionRequest
from features.transactions.ledger import active_trade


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


def get_transaction(db, tid):
    return db.get(Transaction, tid)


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
    parsed_start = None
    parsed_end = None
    if start_date and isinstance(start_date, str):
        try:
            parsed_start = date.fromisoformat(start_date)
        except ValueError:
            raise ApplicationError(422, "开始日期格式无效，须为 YYYY-MM-DD") from None
        q = q.filter(Transaction.date >= parsed_start)
    if end_date and isinstance(end_date, str):
        try:
            parsed_end = date.fromisoformat(end_date)
        except ValueError:
            raise ApplicationError(422, "结束日期格式无效，须为 YYYY-MM-DD") from None
        q = q.filter(Transaction.date <= parsed_end)
    if parsed_start and parsed_end and parsed_start > parsed_end:
        raise ApplicationError(422, "开始日期不能晚于结束日期")
    return q.order_by(Transaction.date.desc(), Transaction.id.desc()).all()


def reversal(db, tid):
    return db.scalar(select(TradeLedgerEvent).filter_by(transaction_id=tid, operation="reverse"))


def segment_baseline(db, segment):
    return db.scalar(
        select(TradeLedgerEvent).filter_by(segment=segment, operation="apply")
        .order_by(TradeLedgerEvent.id).limit(1)
    )


def segment_applications(db, segment):
    return db.execute(
        select(TradeLedgerEvent, Transaction)
        .join(Transaction, Transaction.id == TradeLedgerEvent.transaction_id)
        .where(TradeLedgerEvent.segment == segment, TradeLedgerEvent.operation == "apply", active_trade())
        .order_by(TradeLedgerEvent.id)
    ).all()


def add_reversal(db, event):
    db.add(event)
    db.flush()


def events_for_rows(db, rows):
    if not rows:
        return {}
    events = db.scalars(select(TradeLedgerEvent).options(load_only(
        TradeLedgerEvent.transaction_id, TradeLedgerEvent.operation, TradeLedgerEvent.reason,
        TradeLedgerEvent.request_id, TradeLedgerEvent.created_at,
    )).where(TradeLedgerEvent.transaction_id.in_([row.id for row in rows])))
    return {(event.transaction_id, event.operation): event for event in events}
