from datetime import date
from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models import Transaction
from services import transactions
from services.asset_types import AssetType
from services.transaction_rules import TradeAction, TransactionBatch, TransactionCreate

router = APIRouter(prefix="/api/transactions", tags=["transactions"])
RequestKey = Annotated[UUID, Header(alias="Idempotency-Key")]


@router.get("")
def list_transactions(
    type: AssetType | None = Query(None),
    action: TradeAction | None = Query(None),
    keyword: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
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
    items = q.order_by(Transaction.date.desc(), Transaction.id.desc()).all()
    return [transactions.trade_result(t) for t in items]


@router.post("")
def create_transaction(body: TransactionCreate, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.create_transaction(db, body, request_id)


@router.post("/import")
def import_transactions(body: TransactionBatch, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.import_transactions(db, body.transactions, request_id)


@router.put("/{tid}")
def edit_transaction(tid: int, body: TransactionCreate, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.edit_transaction(db, tid, body, request_id)


@router.delete("/{tid}")
def delete_transaction(tid: int, db: Session = Depends(get_db)):
    return transactions.delete_transaction(db, tid)


@router.post("/{tid}/sync")
def sync_transaction(tid: int, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.sync_transaction(db, tid, request_id)
