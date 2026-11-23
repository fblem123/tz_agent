from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models import Holding, Transaction
from services.codes import normalize_asset_code

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


class TransactionCreate(BaseModel):
    type: str           # 'stock' | 'fund'
    code: str
    name: Optional[str] = None
    action: str         # 'buy' | 'sell' | 'dividend'
    amount: Optional[float] = None
    price: Optional[float] = None
    shares: Optional[float] = None
    fee: Optional[float] = 0
    date: date
    notes: Optional[str] = None
    sync_portfolio: Optional[bool] = False


@router.get("")
def list_transactions(
    type: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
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
    return [_to_dict(t) for t in items]


@router.post("")
def create_transaction(body: TransactionCreate, db: Session = Depends(get_db)):
    norm_code = normalize_asset_code(body.type, body.code)
    if not norm_code:
        raise HTTPException(400, "证券/基金代码不能为空")

    t = Transaction(
        type=body.type,
        code=norm_code,
        name=body.name,
        action=body.action,
        amount=body.amount,
        price=body.price,
        shares=body.shares,
        fee=body.fee or 0,
        date=body.date,
        notes=body.notes,
        sync_portfolio=0,
    )
    db.add(t)
    db.commit()
    db.refresh(t)

    if body.sync_portfolio:
        sync_body = body.model_copy(update={"code": norm_code})
        _sync_to_portfolio(sync_body, db)
        t.sync_portfolio = 1
        db.commit()

    return _to_dict(t)


@router.delete("/{tid}")
def delete_transaction(tid: int, db: Session = Depends(get_db)):
    t = db.query(Transaction).filter(Transaction.id == tid).first()
    if not t:
        raise HTTPException(404, "记录不存在")
    db.delete(t)
    db.commit()
    return {"ok": True}


@router.post("/{tid}/sync")
def sync_transaction(tid: int, db: Session = Depends(get_db)):
    t = db.query(Transaction).filter(Transaction.id == tid).first()
    if not t:
        raise HTTPException(404, "记录不存在")
    if t.sync_portfolio:
        raise HTTPException(400, "该记录已同步过持仓")

    norm_code = normalize_asset_code(t.type, t.code)
    t.code = norm_code
    body = TransactionCreate(
        type=t.type,
        code=norm_code,
        name=t.name,
        action=t.action,
        amount=t.amount,
        price=t.price,
        shares=t.shares,
        fee=t.fee,
        date=t.date,
        notes=t.notes,
    )
    _sync_to_portfolio(body, db)
    t.sync_portfolio = 1
    db.commit()
    return {"ok": True}


def _sync_to_portfolio(body: TransactionCreate, db: Session):
    norm_code = normalize_asset_code(body.type, body.code)
    holding = (
        db.query(Holding)
        .filter(Holding.type == body.type, Holding.code.in_([norm_code, body.code.strip()]))
        .first()
    )
    if holding:
        holding.code = norm_code

    fee = float(body.fee or 0.0)
    amt = float(body.amount or 0.0)

    if body.type == "fund":
        if body.action == "buy":
            if holding:
                old_amt = float(holding.holding_amount or 0.0)
                old_rate = float(holding.yield_rate or 0.0)
                denom = 1.0 + old_rate / 100.0
                old_cost = old_amt / denom if denom > 1e-4 else old_amt
                net_add = max(0.0, amt - fee)
                new_amt = round(old_amt + net_add, 2)
                new_cost = old_cost + amt
                holding.holding_amount = new_amt
                holding.yield_rate = round((new_amt - new_cost) / new_cost * 100.0, 2) if new_cost > 0 else 0.0
                if body.name:
                    holding.name = body.name
            else:
                net_amt = round(max(0.0, amt - fee), 2)
                init_rate = round((net_amt - amt) / amt * 100.0, 2) if amt > 0 and fee > 0 else 0.0
                h = Holding(
                    type="fund",
                    code=norm_code,
                    name=body.name,
                    holding_amount=net_amt,
                    yield_rate=init_rate,
                )
                db.add(h)
        elif body.action == "sell" and holding:
            old_amt = float(holding.holding_amount or 0.0)
            new_amt = round(max(0.0, old_amt - amt), 2)
            holding.holding_amount = new_amt
            if new_amt == 0:
                holding.yield_rate = 0.0
        elif body.action == "dividend" and holding:
            # 现金分红摊薄持仓成本，提高持有收益率展示准确性
            old_amt = float(holding.holding_amount or 0.0)
            old_rate = float(holding.yield_rate or 0.0)
            denom = 1.0 + old_rate / 100.0
            old_cost = old_amt / denom if denom > 1e-4 else old_amt
            new_cost = max(0.01, old_cost - max(0.0, amt - fee))
            holding.yield_rate = round((old_amt - new_cost) / new_cost * 100.0, 2) if old_amt > 0 else 0.0

    elif body.type == "stock":
        price = float(body.price or 0.0)
        shares = float(body.shares or (amt / price if price > 0 else 0.0))
        if body.action == "buy":
            if holding:
                old_shares = float(holding.shares or 0.0)
                old_cost = float(holding.cost_price or 0.0)
                new_shares = old_shares + shares
                total_spend = shares * price + fee if price > 0 else amt + fee
                new_cost = (old_shares * old_cost + total_spend) / new_shares if new_shares > 0 else price
                holding.shares = round(new_shares, 4)
                holding.cost_price = round(new_cost, 4)
                if old_shares <= 0 or not holding.buy_date:
                    holding.buy_date = body.date
                if body.name:
                    holding.name = body.name
            else:
                unit_cost = (shares * price + fee) / shares if (shares > 0 and price > 0) else price
                h = Holding(
                    type="stock",
                    code=norm_code,
                    name=body.name,
                    shares=round(shares, 4),
                    cost_price=round(unit_cost, 4),
                    buy_date=body.date,
                )
                db.add(h)
        elif body.action == "sell" and holding:
            old_shares = float(holding.shares or 0.0)
            holding.shares = round(max(0.0, old_shares - shares), 4)
        elif body.action == "dividend" and holding:
            cur_shares = float(holding.shares or 0.0)
            if cur_shares > 0:
                per_share_div = max(0.0, amt - fee) / cur_shares
                holding.cost_price = round(max(0.0, float(holding.cost_price or 0.0) - per_share_div), 4)

    db.commit()


def _to_dict(t: Transaction) -> dict:
    return {
        "id": t.id,
        "type": t.type,
        "code": normalize_asset_code(t.type, t.code),
        "name": t.name,
        "action": t.action,
        "amount": t.amount,
        "price": t.price,
        "shares": t.shares,
        "fee": t.fee,
        "date": str(t.date),
        "notes": t.notes,
        "sync_portfolio": bool(t.sync_portfolio),
        "created_at": str(t.created_at),
    }
