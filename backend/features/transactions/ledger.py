"""Persist the transaction application order and the evidence used for replay."""
from dataclasses import asdict, fields
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import func, select, tuple_

from database import read_rows
from features.transactions.calculation import Position
from models import Holding, TradeLedgerEvent, Transaction

POSITION_FIELDS = tuple(field.name for field in fields(Position))


def read_position(holding: Holding | None) -> Position | None:
    if holding is None:
        return None
    return Position(**{field: getattr(holding, field) for field in POSITION_FIELDS})


def write_position(holding: Holding, position: Position) -> None:
    for field in POSITION_FIELDS:
        setattr(holding, field, getattr(position, field))


def snapshot(holding):
    position = read_position(holding)
    if position is None:
        return None
    return {"id": holding.id, **asdict(position),
            "buy_date": position.buy_date.isoformat() if position.buy_date else None}


def position_from_snapshot(values) -> Position | None:
    if values is None:
        return None
    return Position(**{field: values[field] for field in POSITION_FIELDS if field != "buy_date"},
                    buy_date=date.fromisoformat(values["buy_date"]) if values["buy_date"] else None)


def latest(db, asset_type, code):
    return db.scalar(select(TradeLedgerEvent).where(
        TradeLedgerEvent.type == asset_type, TradeLedgerEvent.code == code,
    ).order_by(TradeLedgerEvent.id.desc()).limit(1))


def record_application(db, trade, before, after, realized):
    previous = latest(db, trade.type, trade.code)
    continuous = previous is not None and previous.after == before
    previous_profit = Decimal(previous.realized_profit) if previous else Decimal(0)
    db.add(TradeLedgerEvent(
        transaction_id=trade.id, operation="apply", type=trade.type, code=trade.code,
        segment=previous.segment if continuous else str(uuid4()), before=before, after=after,
        realized_profit=str(realized + previous_profit),
        audit=None if continuous else {"opening_realized_profit": str(previous_profit)},
    ))
    # Batch imports read the previous application again within the same transaction.
    db.flush()


def active_trade():
    return ~select(TradeLedgerEvent.id).where(
        TradeLedgerEvent.transaction_id == Transaction.id,
        TradeLedgerEvent.operation == "reverse",
    ).correlate(Transaction).exists()


async def realized_by_holding(holdings: list[Holding]):
    if not holdings:
        return {}
    keys = {(holding.type, holding.code) for holding in holdings}
    newest = select(func.max(TradeLedgerEvent.id)).where(
        tuple_(TradeLedgerEvent.type, TradeLedgerEvent.code).in_(keys),
    ).group_by(TradeLedgerEvent.type, TradeLedgerEvent.code)
    events = await read_rows(select(TradeLedgerEvent).where(TradeLedgerEvent.id.in_(newest)))
    by_asset = {(event.type, event.code): event for event in events}
    return {holding.id: float(event.realized_profit) for holding in holdings
            if (event := by_asset.get((holding.type, holding.code))) and event.after == snapshot(holding)}
