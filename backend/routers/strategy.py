import asyncio
import json
import os
from datetime import date
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, FiniteFloat
from sqlalchemy.orm import Session

from database import get_db
from models import StrategyPreset
from services.market import fetch_stocks, get_eastmoney_stocks
from services.strategy_ranking import DEFAULT_ALGORITHM, RankingAlgorithm, algorithm_catalog, rank_stocks

router = APIRouter(prefix="/api/strategy", tags=["strategy"])

_POOL_PATH = os.path.join(os.path.dirname(__file__), "..", "stock_pool.json")
try:
    with open(_POOL_PATH, encoding="utf-8") as f:
        STOCK_POOL: list = json.load(f)
except Exception:
    STOCK_POOL = [
        "sh600036", "sh601318", "sh600519", "sz000001", "sz000858",
        "sz000333", "sz000651", "sh600887", "sh603288", "sh600900",
    ]


class PresetCreate(BaseModel):
    name: str
    settings: Dict[str, Optional[float]]


async def _fetch_pool(codes: list) -> list:
    """腾讯API兜底：整池单次长URL请求，避免并发连接被代理挂起"""
    quotes = await fetch_stocks(codes)
    seen = set()
    all_stocks = []
    for s in quotes.values():
        c = s.get("code")
        if c and c not in seen:
            seen.add(c)
            all_stocks.append(s)
    return all_stocks


def _apply_filters(
    stocks: list,
    pe_max,
    pb_max,
    roe_min,
    change_min,
    change_max,
    market_cap_min,
    market_cap_max,
    turnover_min,
    turnover_max,
    has_roe: bool = True,
) -> list:
    result = []
    for s in stocks:
        pe = s.get("pe")
        pb = s.get("pb")
        roe = s.get("roe")
        cp = s.get("change_pct", 0) or 0
        cap = s.get("market_cap") or 0
        turnover = s.get("turnover") or 0

        if pe_max is not None and (pe is None or pe <= 0 or pe > pe_max):
            continue
        if pb_max is not None and (pb is None or pb <= 0 or pb > pb_max):
            continue
        if roe_min is not None and has_roe and (roe is None or roe < roe_min):
            continue
        if change_min is not None and cp < change_min:
            continue
        if change_max is not None and cp > change_max:
            continue
        if market_cap_min is not None and cap < market_cap_min:
            continue
        if market_cap_max is not None and cap > market_cap_max:
            continue
        if turnover_min is not None and turnover < turnover_min:
            continue
        if turnover_max is not None and turnover > turnover_max:
            continue
        result.append(s)
    return result


async def _load_universe() -> tuple[list, str]:
    """东财核心池与腾讯兜底池并行拉取，优先东财（含ROE/量比/主力净流入）"""
    pool_task = asyncio.create_task(_fetch_pool(STOCK_POOL))
    try:
        em_stocks = await get_eastmoney_stocks(page=1, page_size=200)
        if em_stocks:
            return em_stocks, "eastmoney"
        pool_stocks = await pool_task
        return [_normalize_tencent(s) for s in pool_stocks], "tencent_pool"
    finally:
        pool_task.cancel()
        await asyncio.gather(pool_task, return_exceptions=True)


@router.get("/algorithms")
def list_algorithms():
    return algorithm_catalog()


@router.get("/screen")
async def screen_stocks(
    pe_max: FiniteFloat | None = Query(None),
    pb_max: FiniteFloat | None = Query(None),
    roe_min: FiniteFloat | None = Query(None),
    change_min: FiniteFloat | None = Query(None),
    change_max: FiniteFloat | None = Query(None),
    market_cap_min: FiniteFloat | None = Query(None),
    market_cap_max: FiniteFloat | None = Query(None),
    turnover_min: FiniteFloat | None = Query(None),
    turnover_max: FiniteFloat | None = Query(None),
    algorithm: RankingAlgorithm = DEFAULT_ALGORITHM,
):
    """多因子选股筛选（东财实时全维度 + 腾讯高可用兜底）"""
    universe, source = await _load_universe()
    filtered = _apply_filters(
        universe,
        pe_max,
        pb_max,
        roe_min,
        change_min,
        change_max,
        market_cap_min,
        market_cap_max,
        turnover_min,
        turnover_max,
        has_roe=(source == "eastmoney"),
    )
    scored = rank_stocks(filtered, algorithm)
    return {"total": len(scored), "source": source, "algorithm": algorithm, "stocks": scored}


@router.get("/daily")
async def daily_recommendations(algorithm: RankingAlgorithm = DEFAULT_ALGORITHM):
    """每日优选：综合评分最高的 12 只核心标的"""
    universe, source = await _load_universe()
    scored = rank_stocks((s for s in universe if (s.get("price") or 0) > 0), algorithm)
    return {
        "date": str(date.today()),
        "source": source,
        "algorithm": algorithm,
        "recommendations": scored[:12],
    }


@router.get("/presets")
def list_presets(db: Session = Depends(get_db)):
    rows = db.query(StrategyPreset).order_by(StrategyPreset.id.desc()).all()
    out = []
    for r in rows:
        try:
            settings = json.loads(r.settings or "{}")
        except Exception:
            settings = {}
        out.append({"id": r.id, "name": r.name, "settings": settings, "created_at": str(r.created_at)})
    return out


@router.post("/presets")
def create_preset(body: PresetCreate, db: Session = Depends(get_db)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "策略名称不能为空")
    p = StrategyPreset(name=name, settings=json.dumps(body.settings, ensure_ascii=False))
    db.add(p)
    db.commit()
    db.refresh(p)
    return {"id": p.id, "name": p.name, "settings": body.settings}


@router.delete("/presets/{preset_id}")
def delete_preset(preset_id: int, db: Session = Depends(get_db)):
    p = db.query(StrategyPreset).filter(StrategyPreset.id == preset_id).first()
    if not p:
        raise HTTPException(404, "预设不存在")
    db.delete(p)
    db.commit()
    return {"ok": True}


def _normalize_tencent(s: dict) -> dict:
    cap = s.get("market_cap")
    return {
        "code": s.get("code", ""),
        "name": s.get("name", ""),
        "price": s.get("price"),
        "change_pct": s.get("change_pct"),
        "pe": s.get("pe"),
        "pb": s.get("pb"),
        "roe": None,
        "market_cap": round(cap, 2) if cap else None,
        "turnover": s.get("turnover"),
        "vol_ratio": s.get("vol_ratio"),
        "net_inflow": None,
        "volume": s.get("volume"),
        "amount": s.get("amount"),
    }
