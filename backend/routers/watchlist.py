from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import WatchItem
from services.asset_types import AssetType
from services.codes import normalize_asset_code, normalize_fund_code, normalize_stock_code
from services.fund import analyze_fund, fetch_funds, search_fund
from services.market import analyze_stock, fetch_stocks, search_stock

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


class WatchCreate(BaseModel):
    type: AssetType
    code: str
    name: Optional[str] = None


@router.get("")
async def list_watchlist(db: Session = Depends(get_db)):
    items = db.query(WatchItem).order_by(WatchItem.added_at.desc()).all()

    stock_codes = [normalize_stock_code(i.code) for i in items if i.type == "stock"]
    fund_codes = [normalize_fund_code(i.code) for i in items if i.type == "fund"]

    stock_data = await fetch_stocks(stock_codes) if stock_codes else {}
    fund_data = await fetch_funds(fund_codes) if fund_codes else {}
    markets = {AssetType.STOCK: stock_data, AssetType.FUND: fund_data}

    result = []
    for i in items:
        norm = normalize_asset_code(i.type, i.code)
        quotes = markets.get(i.type, {})
        market = quotes.get(norm) or quotes.get(i.code) or {}
        row = {
            "id": i.id,
            "type": i.type,
            "code": norm,
            "name": i.name or market.get("name"),
            "added_at": str(i.added_at),
            "market": market,
        }
        result.append(row)

    return result


@router.post("")
def add_watch(body: WatchCreate, db: Session = Depends(get_db)):
    norm_code = normalize_asset_code(body.type, body.code)
    if not norm_code:
        raise HTTPException(400, "代码不能为空")
    exists = (
        db.query(WatchItem)
        .filter(WatchItem.type == body.type, WatchItem.code.in_([norm_code, body.code.strip()]))
        .first()
    )
    if exists:
        raise HTTPException(400, "该标的已在自选列表中")
    item = WatchItem(type=body.type, code=norm_code, name=body.name)
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.delete("/{item_id}")
def remove_watch(item_id: int, db: Session = Depends(get_db)):
    item = db.query(WatchItem).filter(WatchItem.id == item_id).first()
    if not item:
        raise HTTPException(404, "自选记录不存在")
    db.delete(item)
    db.commit()
    return {"ok": True}


@router.get("/fund/{code}/analysis")
async def fund_analysis(code: str):
    """基金深度分析：净值、5日/10日均价、评分、操作建议、资金流向"""
    return await analyze_fund(normalize_fund_code(code))


@router.get("/stock/{code}/analysis")
async def stock_analysis(code: str, days: int = Query(60, ge=20, le=200)):
    """股票深度分析：行情 + 多周期蜡烛K线(含MA5/10/20与成交量) + 信号指标 + 操作建议"""
    data = await analyze_stock(normalize_stock_code(code), days=days)
    if not data:
        raise HTTPException(404, "无法获取该股票的分析数据")
    return data


@router.get("/search")
async def search(keyword: str, type: AssetType = AssetType.STOCK):
    if type == "fund":
        return await search_fund(keyword)
    return await search_stock(keyword)
