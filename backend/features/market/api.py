from fastapi import APIRouter, HTTPException

from integrations.market.funds import fetch_fund
from integrations.market.stocks import fetch_market_indices, fetch_stock
from shared.assets.codes import normalize_fund_code, normalize_stock_code

router = APIRouter(prefix="/api/market", tags=["market"])


@router.get("/indices")
async def get_indices():
    return await fetch_market_indices()


@router.get("/stock/{code}")
async def get_stock(code: str):
    data = await fetch_stock(normalize_stock_code(code))
    if not data:
        raise HTTPException(404, "未获取到对应股票行情")
    return data


@router.get("/fund/{code}")
async def get_fund(code: str):
    data = await fetch_fund(normalize_fund_code(code))
    if not data:
        raise HTTPException(404, "未获取到对应基金估值")
    return data
