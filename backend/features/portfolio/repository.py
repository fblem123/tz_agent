"""Portfolio data access used by the portfolio and assistant services."""
from sqlalchemy import func, select

from database import read_rows
from models import Holding


async def snapshot(limit=None):
    query = select(Holding)
    if limit is not None:
        query = query.order_by(Holding.id).limit(limit)
    return await read_rows(query)


def all_holdings(db):
    return db.query(Holding).all()


def find(db, asset_type, code, *, lock=False):
    query = db.query(Holding).filter_by(type=asset_type, code=code)
    return (query.with_for_update() if lock else query).first()


def get(db, holding_id, *, lock=False):
    query = db.query(Holding).filter_by(id=holding_id)
    return (query.populate_existing().with_for_update() if lock else query).first()


def add(db, values):
    row = Holding(**values)
    db.add(row)
    return row


def refresh(db, row):
    db.refresh(row)


def flush(db):
    db.flush()


def remove(db, row):
    db.delete(row)
    db.commit()


def lock_matching(db, asset_type, aliases):
    return (
        db.query(Holding)
        .filter(Holding.type == asset_type, func.lower(func.trim(Holding.code)).in_(aliases))
        .order_by(Holding.id).with_for_update().limit(2).all()
    )


def insert_candidate(db, row):
    with db.begin_nested():
        db.add(row)
        db.flush()
