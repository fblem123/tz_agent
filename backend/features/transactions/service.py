import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from shared.errors import ApplicationError
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import workspace_id
from models import Holding, TradeLedgerEvent, Transaction
from features.portfolio import repository as portfolio_repository
from features.transactions import ledger, repository
from features.transactions.calculation import (
    apply_trade, remaining_after_sell, replay_conflict, replay_trades, sell_quantity,
)
from shared.assets.codes import normalize_asset_code
from shared.assets.persistence import is_asset_conflict, lock_asset, require_code
from features.transactions.rules import TradeAction, TransactionCreate, require_sync_date, require_unsynced

MARKET_TIMEZONE = timezone(timedelta(hours=8))


def _market_today():
    return datetime.now(MARKET_TIMEZONE).date()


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
        remaining_after_sell(body, ledger.read_position(_lock_holding(body, db)), sell_quantity(body))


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


def edit_transaction(db: Session, tid: int, body: TransactionCreate, request_id):
    body = _normalize(body)

    def apply():
        row = repository.lock_transaction(db, tid)
        require_unsynced(row.sync_portfolio)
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
            require_unsynced(row.sync_portfolio)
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
            transaction.shares = float(sell_quantity(body))
        transaction.sync_portfolio = 1
        ledger.record_application(db, transaction, *application)
        return {"ok": True}

    return _execute(db, request_id, {"operation": "sync", "transaction_id": tid}, apply)


def _sync_to_portfolio(body: TransactionCreate, db: Session):
    if body.action == TradeAction.SELL:
        require_sync_date(body.date, _market_today())
    holding = _lock_holding(body, db)
    before = ledger.snapshot(holding)
    position, realized = apply_trade(body, ledger.read_position(holding))
    if holding is None:
        try:
            candidate = Holding(type=body.type, code=body.code)
            ledger.write_position(candidate, position)
            portfolio_repository.insert_candidate(db, candidate)
            holding = candidate
        except IntegrityError as error:
            if not is_asset_conflict(error, "holdings"):
                raise
            holding = _lock_holding(body, db)
            if holding is None:
                raise
            before = ledger.snapshot(holding)
            position, realized = apply_trade(body, ledger.read_position(holding))
    holding.code = body.code
    ledger.write_position(holding, position)
    return before, ledger.snapshot(holding), realized


def reverse_transaction(db, tid, reason, request_id):
    def apply():
        target = repository.get_transaction(db, tid)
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
        def entries():
            for event, trade in events:
                if event.transaction_id == tid:
                    continue
                try:
                    body = _normalize(TransactionCreate.model_validate(trade, from_attributes=True))
                except (ApplicationError, ValidationError) as error:
                    detail = error.detail if isinstance(error, ApplicationError) else "流水字段不合法。"
                    raise replay_conflict(trade.id, trade.date, detail) from error
                yield trade.id, body

        projected, realized, replay = replay_trades(
            ledger.position_from_snapshot(baseline), Decimal(opening.audit["opening_realized_profit"]), entries(),
        )

        if projected is None:
            invalidated = portfolio_repository.remove(db, holding) if holding is not None else []
            after = None
        else:
            invalidated = portfolio_repository.invalidate_yield_evidence(db, holding)
            if holding is None:
                holding = portfolio_repository.add(db, {"type": target.type, "code": code})
            holding.code = code
            ledger.write_position(holding, projected)
            portfolio_repository.flush(db)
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
