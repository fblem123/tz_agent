from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from database import get_db
from features.transactions import repository
from features.transactions import service as transactions
from shared.assets.types import AssetType
from features.transactions.rules import TradeAction, TransactionBatch, TransactionCreate, TransactionDeletionBatch, TransactionReversal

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
    rows = repository.list_rows(db, type, action, keyword, start_date, end_date)
    events = repository.events_for_rows(db, rows)
    return [transactions.trade_result(row, tracked=(row.id, "apply") in events,
                                      reversal=events.get((row.id, "reverse"))) for row in rows]


@router.post("")
def create_transaction(body: TransactionCreate, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.create_transaction(db, body, request_id)


@router.post("/import")
def import_transactions(body: TransactionBatch, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.import_transactions(db, body.transactions, request_id)


@router.post("/bulk-delete")
def delete_transactions(body: TransactionDeletionBatch, db: Session = Depends(get_db)):
    return transactions.delete_transactions(db, body.ids)


@router.put("/{tid}")
def edit_transaction(tid: int, body: TransactionCreate, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.edit_transaction(db, tid, body, request_id)


@router.delete("/{tid}")
def delete_transaction(tid: int, db: Session = Depends(get_db)):
    return transactions.delete_transaction(db, tid)


@router.post("/{tid}/sync")
def sync_transaction(tid: int, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.sync_transaction(db, tid, request_id)


@router.post("/{tid}/reversal")
def reverse_transaction(tid: int, body: TransactionReversal, request_id: RequestKey, db: Session = Depends(get_db)):
    return transactions.reverse_transaction(db, tid, body.reason, request_id)


@router.get("/{tid}/reversal")
def read_reversal(tid: int, db: Session = Depends(get_db)):
    return transactions.read_reversal(db, tid)
