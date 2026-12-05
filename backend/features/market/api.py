from fastapi import APIRouter, HTTPException

from integrations.market.client import fetch_fund, fetch_market_indices, fetch_stock
from shared.assets.codes import classify_asset_code

router = APIRouter(prefix="/api/market", tags=["market"])


@router.get("/indices")
async def get_indices():
    return await fetch_market_indices()


@router.get("/stock/{code}")
async def get_stock(code: str):
    norm, _ = classify_asset_code("stock", code)
    if not norm:
        raise HTTPException(422, "证券代码无效")
    data = await fetch_stock(norm)
    if not data:
        raise HTTPException(404, "未获取到对应股票行情")
    return data


@router.get("/fund/{code}")
async def get_fund(code: str):
    norm, _ = classify_asset_code("fund", code)
    if not norm:
        raise HTTPException(422, "基金代码无效")
    data = await fetch_fund(norm)
    if not data:
        raise HTTPException(404, "未获取到对应基金估值")
    return data
