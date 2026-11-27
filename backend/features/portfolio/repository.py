"""Portfolio data access used by the portfolio and assistant services."""
from sqlalchemy import delete, func, select, tuple_

from database import read_rows
from models import FundPeriod, Holding, Transaction


async def snapshot(limit=None, *, holding_id=None):
    query = select(Holding)
    if holding_id is not None:
        query = query.where(Holding.id == holding_id)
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
    if row.type == "fund":
        db.execute(delete(FundPeriod).where(FundPeriod.holding_id == row.id))
    db.delete(row)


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


async def fund_periods(keys):
    if not keys:
        return {}
    rows = await read_rows(select(FundPeriod).where(tuple_(FundPeriod.holding_id, FundPeriod.nav_date).in_(keys)))
    return {(row.holding_id, row.nav_date): row for row in rows}


def save_fund_period(db, holding, body, pair):
    end, start, nav, previous = pair
    row = db.get(FundPeriod, (holding.id, end))
    if row is None:
        row = FundPeriod(holding_id=holding.id, nav_date=end)
        db.add(row)
    row.code = holding.code
    row.previous_nav_date = start
    row.nav = str(nav)
    row.previous_nav = str(previous)
    row.evidence = body.model_dump(mode="json")


def fund_activity(db, code, start, end):
    rows = db.scalars(select(Transaction).where(
        Transaction.type == "fund", Transaction.code == code,
        Transaction.date > start, Transaction.date <= end,
    ))
    return [row.action for row in rows]


async def fund_period_activity(evidence):
    if not evidence:
        return {}
    periods = list(evidence.values())
    earliest = min(period.previous_nav_date for period in periods)
    latest = max(period.nav_date for period in periods)
    codes = {period.code for period in periods}
    rows = await read_rows(select(Transaction).where(
        Transaction.type == "fund", Transaction.code.in_(codes),
        Transaction.date > earliest, Transaction.date <= latest,
    ))
    by_code = {}
    for row in rows:
        by_code.setdefault(row.code, []).append(row)
    return {
        key: [row.action for row in by_code.get(period.code, ())
              if period.previous_nav_date < row.date <= period.nav_date]
        for key, period in evidence.items()
    }
