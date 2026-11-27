"""Stock ranking policies shared by daily recommendations and screening."""
from collections.abc import Iterable
from enum import StrEnum
from math import isfinite
from typing import Optional


class RankingAlgorithm(StrEnum):
    QUALITY = "quality"
    VALUE = "value"
    MOMENTUM = "momentum"


DEFAULT_ALGORITHM = RankingAlgorithm.QUALITY


def _fval(v) -> Optional[float]:
    if v is None:
        return None
    try:
        value = float(v)
        return value if isfinite(value) else None
    except (TypeError, ValueError):
        return None


def algorithm_catalog():
    return {
        "default": DEFAULT_ALGORITHM,
        "algorithms": [
            {"id": identifier, "label": label, "description": description}
            for identifier, (label, description, _) in _RANKERS.items()
        ],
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


def rank_stocks(stocks: Iterable[dict], algorithm: RankingAlgorithm) -> list[dict]:
    _, _, score = _RANKERS[algorithm]
    ranked = [{**stock, "quality_score": score(stock)} for stock in stocks]
    return sorted(ranked, key=lambda stock: stock["quality_score"], reverse=True)
