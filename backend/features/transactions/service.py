import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext

from shared.errors import ApplicationError
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import workspace_id
from models import Holding, TradeLedgerEvent, Transaction
from features.portfolio import repository as portfolio_repository
from features.transactions import ledger, repository
from shared.assets.codes import normalize_asset_code
from shared.assets.persistence import is_asset_conflict, lock_asset, require_code
from features.transactions.rules import TradeAction, TransactionCreate

SHARE_UNIT = Decimal("0.0001")
MONEY_UNIT = Decimal("0.01")
MARKET_TIMEZONE = timezone(timedelta(hours=8))


def _market_today():
    return datetime.now(MARKET_TIMEZONE).date()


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
        raise ApplicationError(422, f"{label}必须大于 0。")
    if quantity != _rounded(quantity, unit):
        raise ApplicationError(422, f"{label}最多保留 {abs(unit.as_tuple().exponent)} 位小数。")
    try:
        finite = Decimal(str(float(quantity))).is_finite()
    except OverflowError:
        finite = False
    if not finite:
        raise ApplicationError(422, f"{label}超出可记录范围。")
    return quantity


def _lock_holding(body: TransactionCreate, db: Session, *, code=None):
    norm = code or body.code
    lock_asset(db, body.type, norm)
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
    rows = portfolio_repository.lock_matching(db, body.type, aliases)
    if len(rows) > 1:
        raise ApplicationError(409, "该标的存在多条等价持仓，请核对合并后再同步。")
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
        raise ApplicationError(409, "该标的持仓数量异常，请核对后再卖出。")
    if quantity > available:
        available = _rounded(available, unit, ROUND_DOWN)
        raise ApplicationError(409, f"当前可卖 {_display(available)}{label}，申请卖出 {_display(quantity)}{label}。")
    return float(available - quantity)


# The current workspace's schema already scopes idempotency records.
ACCOUNT_ID = "default-ledger"


def _execute(db, request_id, content, apply):
    with repository.write_transaction(db):
        key = (ACCOUNT_ID, str(request_id))
        fingerprint = hashlib.sha256(json.dumps(
            content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode()).hexdigest()
        claimed, entry = repository.claim_request(db, key, fingerprint)
        if claimed is None:
            if entry.fingerprint != fingerprint:
                raise ApplicationError(409, "该请求编号已用于不同的交易内容。")
            return entry.response
        result = apply()
        entry.response = result
        return result


def _transaction_fields(body):
    return body.model_dump(mode="json", exclude={"sync_portfolio"}) | {"date": body.date}


def _check_or_sync_trade(db, body):
    if body.sync_portfolio:
        return _sync_to_portfolio(body, db)
    if body.action == TradeAction.SELL and body.date == _market_today():
        _remaining_after_sell(body, _lock_holding(body, db), _sell_quantity(body))


def _write_new_trade(db, body):
    application = _check_or_sync_trade(db, body)
    row = repository.add_trade(db, _transaction_fields(body), int(body.sync_portfolio))
    if application is not None:
        ledger.record_application(db, row, *application)
    return trade_result(row, tracked=application is not None)


def create_transaction(db: Session, body: TransactionCreate, request_id):
    body = _normalize(body)
    return _execute(db, request_id, {"operation": "create", "trade": body.model_dump(mode="json")},
                    lambda: _write_new_trade(db, body))


def _require_unsynced(row):
    if row.sync_portfolio:
        raise ApplicationError(
            409,
            "已同步流水不可直接编辑或删除，避免流水与持仓不一致。",
            code="SYNCED_TRANSACTION_IMMUTABLE",
        )


def edit_transaction(db: Session, tid: int, body: TransactionCreate, request_id):
    body = _normalize(body)

    def apply():
        row = repository.lock_transaction(db, tid)
        _require_unsynced(row)
        application = _check_or_sync_trade(db, body)
        for field, value in _transaction_fields(body).items():
            setattr(row, field, value)
        row.sync_portfolio = int(body.sync_portfolio)
        if application is not None:
            ledger.record_application(db, row, *application)
        repository.flush(db)
        return trade_result(row, tracked=application is not None)

    return _execute(db, request_id, {"operation": "edit", "transaction_id": tid,
                                    "trade": body.model_dump(mode="json")}, apply)


def import_transactions(db: Session, items: list[TransactionCreate], request_id):
    trades = [_normalize(body) for body in items]

    def apply():
        locked_assets = {(trade.type, trade.code) for trade in trades
                         if trade.sync_portfolio or (trade.action == TradeAction.SELL and trade.date == _market_today())}
        for asset_type, code in sorted(locked_assets):
            lock_asset(db, asset_type, code)
        return {"transactions": [_write_new_trade(db, trade) for trade in trades]}

    return _execute(db, request_id, {"operation": "import", "trades": [
        trade.model_dump(mode="json") for trade in trades
    ]}, apply)


def _normalize(body):
    code = require_code(body.type, body.code)
    return body.model_copy(update={"code": code, "fee": body.fee or 0, "sync_portfolio": bool(body.sync_portfolio)})


def delete_transaction(db: Session, tid: int):
    delete_transactions(db, [tid])
    return {"ok": True}


def delete_transactions(db: Session, ids: list[int]):
    with repository.write_transaction(db):
        rows = [repository.lock_transaction(db, tid) for tid in sorted(set(ids))]
        for row in rows:
            _require_unsynced(row)
        for row in rows:
            repository.remove(db, row)
    return {"deleted": len(rows)}


def sync_transaction(db: Session, tid: int, request_id):
    def apply():
        transaction = repository.lock_transaction(db, tid)
        if transaction.sync_portfolio:
            raise ApplicationError(400, "该记录已同步过持仓")
        try:
            body = _normalize(TransactionCreate.model_validate(transaction, from_attributes=True))
        except ValidationError:
            raise ApplicationError(422, "旧流水含无效的交易类型或数值，请核对并编辑后重试。") from None
        application = _sync_to_portfolio(body, db)
        transaction.code = body.code
        if body.type == "stock" and body.action == TradeAction.SELL:
            transaction.shares = float(_sell_quantity(body))
        transaction.sync_portfolio = 1
        ledger.record_application(db, transaction, *application)
        return {"ok": True}

    return _execute(db, request_id, {"operation": "sync", "transaction_id": tid}, apply)


def _sync_to_portfolio(body: TransactionCreate, db: Session):
    if body.action == TradeAction.SELL and body.date != _market_today():
        raise ApplicationError(409, "卖出同步仅支持北京时间当日交易。历史持仓无法核验，可仅记录流水。")
    holding = _lock_holding(body, db)
    before = ledger.snapshot(holding)
    result, realized = _apply_trade(body, holding)
    if holding is None:
        try:
            portfolio_repository.insert_candidate(db, result)
        except IntegrityError as error:
            if not is_asset_conflict(error, "holdings"):
                raise
            holding = _lock_holding(body, db)
            if holding is None:
                raise
            before = ledger.snapshot(holding)
            result, realized = _apply_trade(body, holding)
    return before, ledger.snapshot(result), realized


def _apply_trade(body, holding):
    if body.action == TradeAction.SELL:
        quantity = _sell_quantity(body)
        remaining = _remaining_after_sell(body, holding, quantity)
        fee = _number(body.fee)
        if body.type == "fund":
            rate = Decimal(1) + _number(holding.yield_rate) / 100
            cost = quantity / rate if rate > Decimal("0.0001") else quantity
            realized = _rounded(quantity - fee - cost, MONEY_UNIT)
            holding.holding_amount = remaining
            if remaining == 0:
                holding.yield_rate = 0.0
        else:
            realized = _rounded(quantity * (_number(body.price) - _number(holding.cost_price)) - fee, MONEY_UNIT)
            holding.shares = remaining
        holding.code = body.code
        return holding, realized

    if holding is None:
        if body.action == TradeAction.DIVIDEND:
            raise ApplicationError(409, "该标的没有持仓，无法同步分红。")
        holding = Holding(type=body.type, code=body.code)
    holding.code = body.code
    fee = float(body.fee or 0.0)
    amt = float(body.amount or 0.0)

    if body.type == "fund":
        if body.action == TradeAction.BUY:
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
                raise ApplicationError(422, "买入股数必须大于 0。")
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
        elif body.action == TradeAction.DIVIDEND and holding:
            cur_shares = float(holding.shares or 0.0)
            if cur_shares > 0:
                per_share_div = max(0.0, amt - fee) / cur_shares
                holding.cost_price = round(max(0.0, float(holding.cost_price or 0.0) - per_share_div), 4)

    return holding, Decimal(0)


def reverse_transaction(db, tid, reason, request_id):
    def apply():
        target = db.get(Transaction, tid)
        if target is None:
            raise ApplicationError(404, "记录不存在")
        if not target.sync_portfolio:
            raise ApplicationError(409, "只有已同步流水可以撤销。")
        code = require_code(target.type, target.code)
        holding = _lock_holding(target, db, code=code)
        if repository.reversal(db, tid):
            raise ApplicationError(409, "该流水已撤销。", code="TRADE_ALREADY_REVERSED")
        latest = ledger.latest(db, target.type, code)
        if latest is None or latest.after != ledger.snapshot(holding):
            raise ApplicationError(409, "持仓缺少可核对的重算基线，或自最近同步后被更改。", code="TRADE_REPLAY_UNVERIFIED")
        events = repository.segment_applications(db, latest.segment)
        if tid not in {event.transaction_id for event, _trade in events}:
            # Previously reversed applications are excluded; the target is still expected to be active.
            raise ApplicationError(409, "该流水不在当前可重算的交易范围内。", code="TRADE_REPLAY_UNVERIFIED")

        opening = repository.segment_baseline(db, latest.segment)
        baseline = opening.before
        projected = Holding(type=target.type, code=code) if baseline is not None else None
        if projected is not None:
            ledger.restore(projected, baseline)
        realized = Decimal(opening.audit["opening_realized_profit"])
        replay = []
        for event, trade in events:
            if event.transaction_id == tid:
                continue
            try:
                body = _normalize(TransactionCreate.model_validate(trade, from_attributes=True))
                projected, profit = _apply_trade(body, projected)
            except (ApplicationError, ValidationError) as error:
                detail = error.detail if isinstance(error, ApplicationError) else "流水字段不合法。"
                raise ApplicationError(409, f"撤销后流水 #{trade.id}（{trade.date}）无法重放：{detail}",
                                       code="TRADE_REPLAY_CONFLICT") from error
            realized += profit
            replay.append({"transaction_id": trade.id, "realized_profit": str(profit)})

        invalidated = portfolio_repository.invalidate_yield_evidence(db, holding)
        if projected is None:
            if holding is not None:
                db.delete(holding)
            after = None
        else:
            if holding is None:
                holding = portfolio_repository.add(db, {"type": target.type, "code": code})
            holding.code = code
            ledger.restore(holding, ledger.snapshot(projected))
            db.flush()
            after = ledger.snapshot(holding)
        reversal = TradeLedgerEvent(
            transaction_id=tid, operation="reverse", type=target.type, code=code,
            segment=latest.segment, before=latest.after, after=after, realized_profit=str(realized),
            actor=workspace_id.get() or "local-owner", reason=reason, request_id=str(request_id),
            created_at=datetime.now(timezone.utc),
            audit={"baseline": baseline, "previous_realized_profit": latest.realized_profit,
                   "replayed": replay, "invalidated_yield_evidence": invalidated},
        )
        repository.add_reversal(db, reversal)
        return reversal_result(reversal) | {"holding": after, "realized_profit": str(realized)}

    return _execute(db, request_id, {"operation": "reverse", "transaction_id": tid, "reason": reason}, apply)


def reversal_result(event):
    timestamp = event.created_at
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return {
        "id": event.id, "transaction_id": event.transaction_id, "reason": event.reason,
        "request_id": event.request_id, "created_at": timestamp.isoformat(),
    }


def read_reversal(db, tid):
    event = repository.reversal(db, tid)
    if event is None:
        raise ApplicationError(404, "撤销记录不存在。")
    return reversal_result(event) | {"actor": event.actor, "before": event.before, "after": event.after,
                                     "realized_profit": event.realized_profit, "audit": event.audit}


def trade_result(t: Transaction, *, tracked=False, reversal=None) -> dict:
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
        "can_reverse": tracked and reversal is None,
        **({"reversal": reversal_result(reversal)} if reversal else {}),
        "created_at": str(t.created_at),
    }
