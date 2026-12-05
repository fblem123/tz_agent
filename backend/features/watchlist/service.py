import asyncio

from shared.errors import ApplicationError
from sqlalchemy.orm import Session

from features.watchlist import repository
from features.watchlist.schemas import WatchCreate
from features.market.analysis import analyze_fund, analyze_stock
from integrations.market.client import fetch_funds, search_fund, fetch_stocks, search_stock
from shared.assets.codes import normalize_asset_code, normalize_fund_code, normalize_stock_code
from shared.assets.persistence import lock_asset, require_code, write_assets
from shared.assets.types import AssetType

async def list_watchlist():
    items = await repository.snapshot()

    stock_codes = [normalize_stock_code(i.code) for i in items if i.type == "stock"]
    fund_codes = [normalize_fund_code(i.code) for i in items if i.type == "fund"]

    async def quotes(fetch, codes):
        return await fetch(codes) if codes else {}

    stock_data, fund_data = await asyncio.gather(
        quotes(fetch_stocks, stock_codes), quotes(fetch_funds, fund_codes),
    )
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


def add_watch(body: WatchCreate, db: Session):
    if not body.code.strip():
        raise ApplicationError(400, "代码不能为空")
    code = require_code(body.type, body.code)
    message = "该标的已在自选列表中"
    with write_assets(db, "watchlist", 400, message):
        lock_asset(db, body.type, code)
        if repository.find(db, body.type, code):
            raise ApplicationError(400, message)
        item = repository.add(db, body.type, code, body.name)
    repository.refresh(db, item)
    return item


def remove_watch(item_id: int, db: Session):
    item = repository.get(db, item_id)
    if not item:
        raise ApplicationError(404, "自选记录不存在")
    repository.remove(db, item)
    return {"ok": True}


async def fund_analysis(code: str):
    """基金深度分析：净值、5日/10日均价、评分、操作建议、资金流向"""
    norm = require_code(AssetType.FUND, code, detail="基金代码无效")
    return await analyze_fund(norm)


async def stock_analysis(code: str, days: int):
    """股票深度分析：行情 + 多周期蜡烛K线(含MA5/10/20与成交量) + 信号指标 + 操作建议"""
    norm = require_code(AssetType.STOCK, code, detail="证券代码无效")
    data = await analyze_stock(norm, days=days)
    if not data:
        raise ApplicationError(404, "无法获取该股票的分析数据")
    return data


async def search(keyword: str, type: AssetType = AssetType.STOCK):
    if type == "fund":
        return await search_fund(keyword)
    return await search_stock(keyword)
