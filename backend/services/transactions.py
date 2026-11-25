import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from database import workspace_id
from models import Holding, Transaction, TransactionRequest
from services.codes import normalize_asset_code
from services.transaction_rules import TradeAction, TransactionCreate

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
    else:
        quantity, unit = _number(body.shares), SHARE_UNIT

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


def _lock_asset(db, asset_type, code):
    if db.get_bind().dialect.name == "postgresql":
        # Serialize trades even when the first buy has not created a holding row yet.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:asset, 0))"),
                   {"asset": f"investment-trade:{workspace_id.get() or 'legacy'}:{asset_type}:{code}"})


def _lock_holding(body: TransactionCreate, db: Session):
    norm = body.code
    _lock_asset(db, body.type, norm)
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


# The current workspace's schema already scopes idempotency records.
ACCOUNT_ID = "default-ledger"


def _execute(db, request_id, content, apply):
    with _write_transaction(db):
        key = (ACCOUNT_ID, str(request_id))
        fingerprint = hashlib.sha256(json.dumps(
            content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode()).hexdigest()
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        # The unique key serializes duplicate requests across workers and processes.
        claimed = db.execute(
            insert(TransactionRequest)
            .values(account_id=key[0], request_id=key[1], fingerprint=fingerprint)
            .on_conflict_do_nothing(index_elements=["account_id", "request_id"])
            .returning(TransactionRequest.request_id)
        ).scalar_one_or_none()
        entry = db.get(TransactionRequest, key)
        if claimed is None:
            if entry.fingerprint != fingerprint:
                raise HTTPException(409, "该请求编号已用于不同的交易内容。")
            return entry.response
        result = apply()
        entry.response = result
        return result


def _transaction_fields(body):
    return body.model_dump(mode="json", exclude={"sync_portfolio"}) | {"date": body.date}


def _check_or_sync_trade(db, body):
    if body.sync_portfolio:
        _sync_to_portfolio(body, db)
    elif body.action == TradeAction.SELL and body.date == _market_today():
        _remaining_after_sell(body, _lock_holding(body, db), _sell_quantity(body))


def _write_new_trade(db, body):
    _check_or_sync_trade(db, body)
    row = Transaction(**_transaction_fields(body), sync_portfolio=int(body.sync_portfolio))
    db.add(row)
    db.flush()
    return trade_result(row)


def create_transaction(db: Session, body: TransactionCreate, request_id):
    body = _normalize(body)
    return _execute(db, request_id, {"operation": "create", "trade": body.model_dump(mode="json")},
                    lambda: _write_new_trade(db, body))


def edit_transaction(db: Session, tid: int, body: TransactionCreate, request_id):
    body = _normalize(body)

    def apply():
        row = _lock_transaction(db, tid)
        if row.sync_portfolio:
            raise HTTPException(409, "已同步流水不可编辑，避免持仓与流水不一致。")
        _check_or_sync_trade(db, body)
        for field, value in _transaction_fields(body).items():
            setattr(row, field, value)
        row.sync_portfolio = int(body.sync_portfolio)
        db.flush()
        return trade_result(row)

    return _execute(db, request_id, {"operation": "edit", "transaction_id": tid,
                                    "trade": body.model_dump(mode="json")}, apply)


def import_transactions(db: Session, items: list[TransactionCreate], request_id):
    trades = [_normalize(body) for body in items]

    def apply():
        locked_assets = {(trade.type, trade.code) for trade in trades
                         if trade.sync_portfolio or (trade.action == TradeAction.SELL and trade.date == _market_today())}
        for asset_type, code in sorted(locked_assets):
            _lock_asset(db, asset_type, code)
        return {"transactions": [_write_new_trade(db, trade) for trade in trades]}

    return _execute(db, request_id, {"operation": "import", "trades": [
        trade.model_dump(mode="json") for trade in trades
    ]}, apply)


def _normalize(body):
    code = normalize_asset_code(body.type, body.code)
    if not code:
        raise HTTPException(400, "证券/基金代码不能为空")
    return body.model_copy(update={"code": code, "fee": body.fee or 0, "sync_portfolio": bool(body.sync_portfolio)})


def _lock_transaction(db, tid):
    transaction = db.query(Transaction).filter(Transaction.id == tid).with_for_update().first()
    if not transaction:
        raise HTTPException(404, "记录不存在")
    return transaction


def delete_transaction(db: Session, tid: int):
    with _write_transaction(db):
        db.delete(_lock_transaction(db, tid))
    return {"ok": True}


def sync_transaction(db: Session, tid: int, request_id):
    def apply():
        transaction = _lock_transaction(db, tid)
        if transaction.sync_portfolio:
            raise HTTPException(400, "该记录已同步过持仓")
        try:
            body = _normalize(TransactionCreate.model_validate(transaction, from_attributes=True))
        except ValidationError:
            raise HTTPException(422, "旧流水含无效的交易类型或数值，请核对并编辑后重试。") from None
        _sync_to_portfolio(body, db)
        transaction.code = body.code
        if body.type == "stock" and body.action == TradeAction.SELL:
            transaction.shares = float(_sell_quantity(body))
        transaction.sync_portfolio = 1
        return {"ok": True}

    return _execute(db, request_id, {"operation": "sync", "transaction_id": tid}, apply)


def _sync_to_portfolio(body: TransactionCreate, db: Session):
    norm_code = body.code
    if body.action == TradeAction.SELL:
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
    if body.action == TradeAction.DIVIDEND and not holding:
        raise HTTPException(409, "该标的没有持仓，无法同步分红。")
    if holding:
        holding.code = norm_code

    fee = float(body.fee or 0.0)
    amt = float(body.amount or 0.0)
    if body.type == "fund" and body.action == TradeAction.BUY and amt <= 0:
        raise HTTPException(422, "买入金额必须大于 0。")

    if body.type == "fund":
        if body.action == TradeAction.BUY:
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
        elif body.action == TradeAction.DIVIDEND and holding:
            # 现金分红摊薄持仓成本，提高持有收益率展示准确性
            old_amt = float(holding.holding_amount or 0.0)
            old_rate = float(holding.yield_rate or 0.0)
            denom = 1.0 + old_rate / 100.0
            old_cost = old_amt / denom if denom > 1e-4 else old_amt
            new_cost = max(0.01, old_cost - max(0.0, amt - fee))
            holding.yield_rate = round((old_amt - new_cost) / new_cost * 100.0, 2) if old_amt > 0 else 0.0

    elif body.type == "stock":
        price = float(body.price or 0.0)
        shares = float(body.shares or 0.0)
        if body.action == TradeAction.BUY:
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
        elif body.action == TradeAction.DIVIDEND and holding:
            cur_shares = float(holding.shares or 0.0)
            if cur_shares > 0:
                per_share_div = max(0.0, amt - fee) / cur_shares
                holding.cost_price = round(max(0.0, float(holding.cost_price or 0.0) - per_share_div), 4)


def trade_result(t: Transaction) -> dict:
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
