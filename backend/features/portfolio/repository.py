"""Portfolio data access used by the portfolio and assistant services."""
from sqlalchemy import delete, func, select, tuple_

from database import read_rows
from models import FundPeriod, Holding, StockDay, Transaction
from features.transactions.ledger import active_trade
from shared.assets.codes import normalize_stock_code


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
    invalidated = invalidate_yield_evidence(db, row)
    db.delete(row)
    return invalidated


def invalidate_yield_evidence(db, holding):
    if holding is None:
        return []
    model = FundPeriod if holding.type == "fund" else StockDay
    records = db.execute(delete(model).where(model.holding_id == holding.id)
                         .returning(*model.__table__.columns)).mappings()
    return [{key: value.isoformat() if hasattr(value, "isoformat") else value
             for key, value in row.items()} for row in records]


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
        Transaction.date > start, Transaction.date <= end, active_trade(),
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
        Transaction.date > earliest, Transaction.date <= latest, active_trade(),
    ))
    by_code = {}
    for row in rows:
        by_code.setdefault(row.code, []).append(row)
    return {
        key: [row.action for row in by_code.get(period.code, ())
              if period.previous_nav_date < row.date <= period.nav_date]
        for key, period in evidence.items()
    }


def _stock_trades(day):
    return select(Transaction).where(
        Transaction.type == "stock", Transaction.date == day, active_trade(),
    ).order_by(Transaction.id)


def stock_trades(db, code, day):
    return [row for row in db.scalars(_stock_trades(day)) if normalize_stock_code(row.code) == code]


async def stock_days(ids, day):
    if not ids:
        return {}
    rows = await read_rows(select(StockDay).where(StockDay.holding_id.in_(ids), StockDay.trade_date == day))
    return {row.holding_id: row for row in rows}


async def stock_day_activity(evidence, day):
    if not evidence:
        return {}
    codes = {row.code for row in evidence.values()}
    rows = await read_rows(_stock_trades(day))
    grouped = {}
    for row in rows:
        code = normalize_stock_code(row.code)
        if code in codes:
            grouped.setdefault(code, []).append(row)
    return grouped


def save_stock_day(db, holding, body, quote_time, previous_close, digest):
    row = db.get(StockDay, (holding.id, body.trade_date))
    if row is None:
        row = StockDay(holding_id=holding.id, trade_date=body.trade_date)
        db.add(row)
    row.code = normalize_stock_code(holding.code)
    row.opening_shares = str(body.opening_shares)
    row.previous_close = str(previous_close)
    row.confirmed_quote_time = quote_time
    row.trade_digest = digest
    row.include_cash_dividends = int(body.include_cash_dividends)
