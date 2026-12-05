from sqlalchemy import select

from database import read_rows
from models import WatchItem


async def snapshot():
    return await read_rows(select(WatchItem).order_by(WatchItem.added_at.desc()))


def find(db, asset_type, code):
    return db.query(WatchItem).filter_by(type=asset_type, code=code).first()


def get(db, item_id):
    return db.get(WatchItem, item_id)


def add(db, asset_type, code, name):
    row = WatchItem(type=asset_type, code=code, name=name)
    db.add(row)
    return row


def refresh(db, row):
    db.refresh(row)


def remove(db, row):
    db.delete(row)
    db.commit()
