import asyncio
import json
import os
from datetime import date
from enum import StrEnum
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import StrategyPreset
from services.market import fetch_stocks, get_eastmoney_stocks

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


class RankingAlgorithm(StrEnum):
    QUALITY = "quality"
    VALUE = "value"
    MOMENTUM = "momentum"


DEFAULT_ALGORITHM = RankingAlgorithm.QUALITY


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


def _fval(v) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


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
    pe_max = _fval(pe_max)
    pb_max = _fval(pb_max)
    roe_min = _fval(roe_min)
    change_min = _fval(change_min)
    change_max = _fval(change_max)
    market_cap_min = _fval(market_cap_min)
    market_cap_max = _fval(market_cap_max)
    turnover_min = _fval(turnover_min)
    turnover_max = _fval(turnover_max)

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
    em_task = asyncio.create_task(get_eastmoney_stocks(page=1, page_size=200))
    pool_task = asyncio.create_task(_fetch_pool(STOCK_POOL))
    em_stocks = await em_task
    if em_stocks:
        pool_task.cancel()
        return em_stocks, "eastmoney"
    pool_stocks = await pool_task
    return [_normalize_tencent(s) for s in pool_stocks], "tencent_pool"


@router.get("/algorithms")
def list_algorithms():
    return {
        "default": DEFAULT_ALGORITHM,
        "algorithms": [
            {"id": identifier, "label": label, "description": description}
            for identifier, (label, description, _) in _RANKERS.items()
        ],
    }


@router.get("/screen")
async def screen_stocks(
    pe_max: Optional[float] = Query(None),
    pb_max: Optional[float] = Query(None),
    roe_min: Optional[float] = Query(None),
    change_min: Optional[float] = Query(None),
    change_max: Optional[float] = Query(None),
    market_cap_min: Optional[float] = Query(None),
    market_cap_max: Optional[float] = Query(None),
    turnover_min: Optional[float] = Query(None),
    turnover_max: Optional[float] = Query(None),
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
    scored = _rank(filtered, algorithm)
    return {"total": len(scored), "source": source, "algorithm": algorithm, "stocks": scored}


@router.get("/daily")
async def daily_recommendations(algorithm: RankingAlgorithm = DEFAULT_ALGORITHM):
    """每日优选：综合评分最高的 12 只核心标的"""
    universe, source = await _load_universe()
    scored = _rank((s for s in universe if (s.get("price") or 0) > 0), algorithm)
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


def _quality_score(s: dict) -> float:
    score = 52.0

    # 涨跌幅动量
    cp = s.get("change_pct", 0) or 0
    if 0 < cp <= 3.5:
        score += cp * 1.8
    elif cp > 3.5:
        score += 6.3 - (cp - 3.5) * 0.6
    elif cp < 0:
        score += max(-10.0, cp * 1.1)

    # PE 估值
    pe = s.get("pe")
    if isinstance(pe, (int, float)) and pe > 0:
        if pe < 15:
            score += 12
        elif pe < 25:
            score += 8
        elif pe < 40:
            score += 3
        elif pe > 80:
            score -= 8

    # PB 估值
    pb = s.get("pb")
    if isinstance(pb, (int, float)) and pb > 0:
        if pb < 1.5:
            score += 8
        elif pb < 3:
            score += 4
        elif pb > 6:
            score -= 5

    # ROE 盈利能力（东财源可用）
    roe = s.get("roe")
    if isinstance(roe, (int, float)):
        if roe >= 15:
            score += 10
        elif roe >= 10:
            score += 6
        elif roe >= 5:
            score += 2
        elif roe < 0:
            score -= 8

    # 量比与换手活跃度
    vr = s.get("vol_ratio")
    if isinstance(vr, (int, float)):
        if 1.0 <= vr <= 2.5:
            score += 4
        elif vr > 5:
            score -= 2

    turnover = s.get("turnover") or 0
    if 1 <= turnover <= 5:
        score += 4
    elif turnover > 12:
        score -= 3

    # 主力净流入（亿元）
    inflow = s.get("net_inflow")
    if isinstance(inflow, (int, float)):
        if inflow >= 1.0:
            score += 6
        elif inflow > 0:
            score += 3
        elif inflow < -1.0:
            score -= 5

    if (s.get("price") or 0) > 0 and abs(cp) < 9.8:
        score += 2

    return round(max(10.0, min(98.0, score)), 1)


def _value_score(stock: dict) -> float:
    pe, pb, roe = (_fval(stock.get(key)) for key in ("pe", "pb", "roe"))
    # Missing or non-positive valuations receive no valuation points.
    earnings = min(45, 450 / pe) if pe is not None and pe > 0 else 0
    book = min(30, 30 / pb) if pb is not None and pb > 0 else 0
    profitability = min(25, max(0, (roe or 0) * 1.25))
    return round(earnings + book + profitability, 1)


def _momentum_score(stock: dict) -> float:
    change, volume, turnover = (_fval(stock.get(key)) or 0 for key in ("change_pct", "vol_ratio", "turnover"))
    return round(
        min(60, max(0, 30 + 6 * change))
        + min(25, max(0, 10 * volume))
        + min(15, max(0, 3 * turnover)),
        1,
    )


_RANKERS = {
    RankingAlgorithm.QUALITY: ("综合评分", "综合估值、盈利能力、量价和资金流向", _quality_score),
    RankingAlgorithm.VALUE: ("估值优先", "优先低 PE、低 PB 和较高 ROE", _value_score),
    RankingAlgorithm.MOMENTUM: ("动量优先", "优先当日涨幅、量比和换手率", _momentum_score),
}


def _rank(stocks, algorithm: RankingAlgorithm) -> list[dict]:
    _, _, score = _RANKERS[algorithm]
    ranked = [{**stock, "quality_score": score(stock)} for stock in stocks]
    return sorted(ranked, key=lambda stock: stock["quality_score"], reverse=True)
