from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import func, or_, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from database import get_db
from models import Holding, Transaction
from services.codes import normalize_asset_code

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


class TransactionCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    type: Literal["stock", "fund"]
    code: str
    name: Optional[str] = None
    action: Literal["buy", "sell", "dividend"]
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


SHARE_UNIT = Decimal("0.0001")
MONEY_UNIT = Decimal("0.01")
MARKET_TIMEZONE = timezone(timedelta(hours=8))


def _market_today():
    return datetime.now(MARKET_TIMEZONE).date()


@contextmanager
def _write_transaction(db: Session):
    try:
        with db.begin():
            if db.get_bind().dialect.name == "sqlite":
                # Acquire the writer slot before reading either the ledger or holdings.
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield
    except OperationalError as exc:
        if (getattr(exc.orig, "sqlite_errorname", "") or "").startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
            raise HTTPException(409, "账本正在更新，请稍后重试。") from None
        raise


def _rounded(value, unit, rounding=ROUND_HALF_UP):
    with localcontext() as context:
        context.prec = max(28, value.adjusted() + 8)
        return value.quantize(unit, rounding=rounding)


def _number(value):
    return Decimal(str(value if value is not None else 0))


def _sell_quantity(body: TransactionCreate):
    if body.type == "fund":
        quantity, unit = _number(body.amount), MONEY_UNIT
    elif body.shares is not None:
        quantity, unit = _number(body.shares), SHARE_UNIT
    elif body.price and body.price > 0:
        unit = SHARE_UNIT
        quantity = _rounded(_number(body.amount) / _number(body.price), unit)
    else:
        quantity, unit = Decimal(0), SHARE_UNIT

    label = "卖出金额" if body.type == "fund" else "卖出股数"
    if quantity <= 0:
        raise HTTPException(422, f"{label}必须大于 0。")
    if quantity != _rounded(quantity, unit):
        raise HTTPException(422, f"{label}最多保留 {abs(unit.as_tuple().exponent)} 位小数。")
    try:
        finite = Decimal(str(float(quantity))).is_finite()
    except OverflowError:
        finite = False
    if not finite:
        raise HTTPException(422, f"{label}超出可记录范围。")
    return quantity


def _lock_holding(body: TransactionCreate, db: Session):
    norm = body.code
    if db.get_bind().dialect.name == "postgresql":
        # Serialize trades even when the first buy has not created a holding row yet.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:asset, 0))"),
                   {"asset": f"investment-trade:{body.type}:{norm}"})
    aliases = {norm.lower()}
    if body.type == "fund":
        aliases.add(f"{norm.lower()}.of")
    elif len(norm) > 2 and norm[:2] in ("sh", "sz", "bj") and norm[2:].isdigit():
        prefix, digits = norm[:2], norm[2:]
        aliases.add(f"{digits}.{prefix}")
        if normalize_asset_code("stock", digits) == norm:
            aliases.add(digits)
        if prefix == "sh":
            aliases.add(f"{digits}.ss")
    rows = (
        db.query(Holding)
        .filter(Holding.type == body.type, func.lower(func.trim(Holding.code)).in_(aliases))
        .order_by(Holding.id).with_for_update().limit(2).all()
    )
    if len(rows) > 1:
        raise HTTPException(409, "该标的存在多条等价持仓，请核对合并后再同步。")
    return rows[0] if rows else None


def _display(quantity):
    rendered = format(quantity, "f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def _remaining_after_sell(body, holding, quantity):
    unit = MONEY_UNIT if body.type == "fund" else SHARE_UNIT
    label = " 元" if body.type == "fund" else " 股"
    raw = None if not holding else holding.holding_amount if body.type == "fund" else holding.shares
    available = _number(raw)
    if not available.is_finite() or available < 0:
        raise HTTPException(409, "该标的持仓数量异常，请核对后再卖出。")
    if quantity > available:
        available = _rounded(available, unit, ROUND_DOWN)
        raise HTTPException(409, f"当前可卖 {_display(available)}{label}，申请卖出 {_display(quantity)}{label}。")
    return float(available - quantity)


@router.post("")
def create_transaction(body: TransactionCreate, db: Session = Depends(get_db)):
    norm_code = normalize_asset_code(body.type, body.code)
    if not norm_code:
        raise HTTPException(400, "证券/基金代码不能为空")
    body = body.model_copy(update={"code": norm_code})
    quantity = _sell_quantity(body) if body.action == "sell" else None
    with _write_transaction(db):
        if body.sync_portfolio:
            _sync_to_portfolio(body, db)
        elif quantity is not None and body.date == _market_today():
            _remaining_after_sell(body, _lock_holding(body, db), quantity)
        t = Transaction(
            **body.model_dump(exclude={"sync_portfolio", "fee", "shares"}),
            shares=float(quantity) if quantity is not None and body.type == "stock" else body.shares,
            fee=body.fee or 0, sync_portfolio=int(bool(body.sync_portfolio)),
        )
        db.add(t)
        db.flush()
        result = _to_dict(t)
    return result


@router.delete("/{tid}")
def delete_transaction(tid: int, db: Session = Depends(get_db)):
    with _write_transaction(db):
        t = db.query(Transaction).filter(Transaction.id == tid).with_for_update().first()
        if not t:
            raise HTTPException(404, "记录不存在")
        db.delete(t)
    return {"ok": True}


@router.post("/{tid}/sync")
def sync_transaction(tid: int, db: Session = Depends(get_db)):
    with _write_transaction(db):
        t = db.query(Transaction).filter(Transaction.id == tid).with_for_update().first()
        if not t:
            raise HTTPException(404, "记录不存在")
        if t.sync_portfolio:
            raise HTTPException(400, "该记录已同步过持仓")
        norm_code = normalize_asset_code(t.type, t.code)
        try:
            body = TransactionCreate(
                type=t.type, code=norm_code, name=t.name, action=t.action, amount=t.amount,
                price=t.price, shares=t.shares, fee=t.fee, date=t.date, notes=t.notes,
            )
        except ValidationError:
            raise HTTPException(422, "旧流水含无效的交易类型或数值，请核对后重新录入。") from None
        if not norm_code:
            raise HTTPException(400, "证券/基金代码不能为空")
        _sync_to_portfolio(body, db)
        t.code = norm_code
        if body.type == "stock" and body.action == "sell":
            t.shares = float(_sell_quantity(body))
        t.sync_portfolio = 1
    return {"ok": True}


def _sync_to_portfolio(body: TransactionCreate, db: Session):
    norm_code = body.code
    if body.action == "sell":
        quantity = _sell_quantity(body)
        if body.date != _market_today():
            raise HTTPException(409, "卖出同步仅支持北京时间当日交易。历史持仓无法核验，可仅记录流水。")
        holding = _lock_holding(body, db)
        remaining = _remaining_after_sell(body, holding, quantity)
        holding.code = norm_code
        if body.type == "fund":
            holding.holding_amount = remaining
            if remaining == 0:
                holding.yield_rate = 0.0
        else:
            holding.shares = remaining
        return

    holding = _lock_holding(body, db)
    if body.action == "dividend" and not holding:
        raise HTTPException(409, "该标的没有持仓，无法同步分红。")
    if holding:
        holding.code = norm_code

    fee = float(body.fee or 0.0)
    amt = float(body.amount or 0.0)
    if body.type == "fund" and body.action == "buy" and amt <= 0:
        raise HTTPException(422, "买入金额必须大于 0。")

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
        shares = float(body.shares if body.shares is not None else (amt / price if price > 0 else 0.0))
        if body.action == "buy":
            if not Decimal(str(shares)).is_finite() or round(shares, 4) <= 0:
                raise HTTPException(422, "买入股数必须大于 0。")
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
        elif body.action == "dividend" and holding:
            cur_shares = float(holding.shares or 0.0)
            if cur_shares > 0:
                per_share_div = max(0.0, amt - fee) / cur_shares
                holding.cost_price = round(max(0.0, float(holding.cost_price or 0.0) - per_share_div), 4)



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
