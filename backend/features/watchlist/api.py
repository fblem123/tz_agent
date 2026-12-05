from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from database import get_db
from features.watchlist import service
from features.watchlist.schemas import WatchCreate
from shared.assets.types import AssetType

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


@router.get("")
async def list_watchlist():
    return await service.list_watchlist()


@router.post("")
def add_watch(body: WatchCreate, db: Session = Depends(get_db)):
    return service.add_watch(body, db)


@router.delete("/{item_id}")
def remove_watch(item_id: int, db: Session = Depends(get_db)):
    return service.remove_watch(item_id, db)


@router.get("/fund/{code}/analysis")
async def fund_analysis(code: str):
    return await service.fund_analysis(code)


@router.get("/stock/{code}/analysis")
async def stock_analysis(code: str, days: int = Query(60, ge=20, le=200)):
    return await service.stock_analysis(code, days)


@router.get("/search")
async def search(keyword: str, type: AssetType = AssetType.STOCK):
    return await service.search(keyword, type)
