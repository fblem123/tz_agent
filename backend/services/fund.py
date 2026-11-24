"""
天天基金 API + 东方财富基金净值/流向封装
"""
import asyncio
import json
import re
from typing import Dict, List, Optional

import aiohttp

from services.observability import event
from services.codes import normalize_fund_code
from services.http_client import TTLCache, get_http_session

_fund_cache = TTLCache(default_ttl=5.0, max_size=512)
_history_cache = TTLCache(default_ttl=120.0, max_size=256)

_HEADERS = {
    "Referer": "https://fund.eastmoney.com/",
}

_TENCENT_HEADERS = {
    "Referer": "https://finance.qq.com/",
}


async def fetch_fund(code: str) -> Optional[Dict]:
    """获取基金净值（腾讯基金行情；盘中估值接口已下线，估值回退为最新确认净值）"""
    norm = normalize_fund_code(code)
    if not norm:
        return None

    cached = _fund_cache.get(f"f:{norm}")
    if cached is not None:
        return cached

    url = f"http://qt.gtimg.cn/q=jj{norm}"
    try:
        session = await get_http_session()
        raw = None
        for attempt in range(2):
            try:
                async with session.get(
                    url,
                    headers=_TENCENT_HEADERS,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    raw = await resp.read()
                break
            except Exception:
                if attempt == 1:
                    raise
        text = raw.decode("gbk", errors="replace")

        match = re.search(r'v_jj\w+="([^"]*)"', text)
        if not match:
            return None
        parts = match.group(1).split("~")
        if len(parts) < 9:
            return None
        nav = float(parts[5] or 0)
        if nav <= 0:
            return None

        history = await fetch_fund_history(norm, 2)
        latest = history[0] if history else {}
        nav_date = parts[8].strip() or latest.get("date", "")
        data = {
            "code": norm,
            "name": parts[1].strip(),
            "nav_date": nav_date,
            "nav": nav,
            "est_nav": nav,
            "est_change_pct": float(latest.get("change_pct") or 0),
            "est_time": nav_date,
        }
        _fund_cache.set(f"f:{norm}", data)
        return data
    except Exception as e:
        event("fund_upstream_error", error_type=type(e).__name__)
        return None


async def fetch_funds(codes: List[str]) -> Dict[str, Dict]:
    if not codes:
        return {}
    norm_list = [normalize_fund_code(c) for c in codes]
    tasks = [fetch_fund(nc) for nc in norm_list]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    out: Dict[str, Dict] = {}
    for orig, norm, r in zip(codes, norm_list, results):
        if r and not isinstance(r, Exception):
            out[norm] = r
            out[orig] = r
    return out


async def search_fund(keyword: str) -> List[Dict]:
    """搜索基金（自动转义查询词）"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    url = "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"
    params = {
        "callback": "jQuery",
        "m": "1",
        "key": kw,
        "count": "12",
    }
    try:
        session = await get_http_session()
        async with session.get(
            url,
            params=params,
            headers=_HEADERS,
            timeout=aiohttp.ClientTimeout(total=8),
        ) as resp:
            text = await resp.text(encoding="utf-8", errors="replace")

        match = re.search(r"jQuery\((\{.*\})\)", text, re.DOTALL)
        if not match:
            return []

        data = json.loads(match.group(1))
        items = data.get("Datas", []) or []
        return [
            {"code": str(item.get("CODE", "")).strip(), "name": str(item.get("NAME", "")).strip()}
            for item in items
            if item.get("CODE") and item.get("NAME")
        ]
    except Exception as e:
        event("fund_upstream_error", error_type=type(e).__name__)
        return []


async def fetch_fund_history(code: str, page_size: int = 20) -> List[Dict]:
    """获取基金历史净值（东方财富）"""
    norm = normalize_fund_code(code)
    if not norm:
        return []
    cache_key = f"fh:{norm}:{page_size}"
    cached = _history_cache.get(cache_key)
    if cached is not None:
        return cached

    url = "https://api.fund.eastmoney.com/f10/lsjz"
    params = {
        "callback": "jQuery",
        "fundCode": norm,
        "pageIndex": "1",
        "pageSize": str(page_size),
        "startDate": "",
        "endDate": "",
        "_": "1",
    }
    try:
        session = await get_http_session()
        async with session.get(
            url,
            params=params,
            headers=_HEADERS,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            text = await resp.text(encoding="utf-8", errors="replace")

        match = re.search(r"jQuery\((\{.*\})\)", text, re.DOTALL)
        if not match:
            return []

        data = json.loads(match.group(1))
        lst = (data.get("Data") or {}).get("LSJZList") or []
        history = [
            {
                "date": item.get("FSRQ"),
                "nav": float(item.get("DWJZ") or 0),
                "acc_nav": float(item.get("LJJZ") or 0),
                "change_pct": float(item.get("JZZZL")) if item.get("JZZZL") not in (None, "") else 0.0,
            }
            for item in lst
        ]
        _history_cache.set(cache_key, history)
        return history
    except Exception as e:
        event("fund_upstream_error", error_type=type(e).__name__)
        return []


async def fetch_fund_flow(code: str) -> Dict:
    """获取基金资金净流入（东方财富申购赎回接口）"""
    norm = normalize_fund_code(code)
    url = "https://fundmobapi.eastmoney.com/FundMApi/FundNetFlowNew.ashx"
    params = {
        "FCODE": norm,
        "deviceid": "Wap",
        "plat": "Wap",
        "product": "EFund",
        "version": "6.3.6",
        "Sessionid": "1",
    }
    try:
        session = await get_http_session()
        async with session.get(
            url,
            params=params,
            headers=_HEADERS,
            timeout=aiohttp.ClientTimeout(total=8),
        ) as resp:
            text = await resp.text(encoding="utf-8", errors="replace")
            if not text or not text.strip():
                return {}
            data = json.loads(text)

        body = data.get("Datas") or {}
        if not body:
            return {}
        return {
            "net_inflow": body.get("NETINFLOW"),
            "net_inflow_rate": body.get("NETINFLOWRATE"),
            "buy_amount": body.get("PURCHASEAMT"),
            "sell_amount": body.get("REDEEMAMT"),
            "date": body.get("FSRQ"),
        }
    except Exception as e:
        event("fund_upstream_error", error_type=type(e).__name__)
        return {}


async def analyze_fund(code: str) -> Dict:
    """基金深度分析：净值、5日/10日均价、评分、操作建议、资金流向"""
    norm = normalize_fund_code(code)
    # 串行请求：代理环境下并发连接易被挂起
    fund_info = await fetch_fund(norm)
    history = await fetch_fund_history(norm, 20)
    flow = await fetch_fund_flow(norm)

    if not fund_info:
        fund_info = {}

    nav_5 = [h["nav"] for h in history[:5] if h.get("nav")]
    nav_10 = [h["nav"] for h in history[:10] if h.get("nav")]
    avg_5 = round(sum(nav_5) / len(nav_5), 4) if nav_5 else None
    avg_10 = round(sum(nav_10) / len(nav_10), 4) if nav_10 else None

    score = _compute_score(fund_info, history)
    suggestion = _suggest(fund_info, history, avg_5)

    return {
        "code": norm,
        "fund": fund_info,
        "history": history,
        "flow": flow,
        "avg_nav_5d": avg_5,
        "avg_nav_10d": avg_10,
        "score": score,
        "suggestion": suggestion,
    }


def _compute_score(fund_info: Dict, history: List[Dict]) -> float:
    score = 5.5
    est_pct = fund_info.get("est_change_pct", 0) or 0
    if est_pct > 1:
        score += 1.5
    elif est_pct > 0.5:
        score += 0.8
    elif est_pct < -1:
        score -= 1.5
    elif est_pct < -0.5:
        score -= 0.8

    if len(history) >= 5:
        recent = [float(h.get("change_pct") or 0) for h in history[:5]]
        pos = sum(1 for x in recent if x > 0)
        score += (pos - 2.5) * 0.4

    if len(history) >= 10:
        cum_10 = sum(float(h.get("change_pct") or 0) for h in history[:10])
        if cum_10 > 3:
            score += 0.8
        elif cum_10 < -3:
            score -= 0.8

    return round(max(1.0, min(10.0, score)), 1)


def _suggest(fund_info: Dict, history: List[Dict], avg_5: Optional[float]) -> str:
    est_pct = fund_info.get("est_change_pct", 0) or 0
    est_nav = fund_info.get("est_nav", 0) or 0

    if avg_5 and est_nav:
        if est_nav > avg_5 * 1.01 and est_pct > 0.3:
            return "净值站稳 5 日均线之上，短期趋势向好，可分批跟进或持有待涨。"
        elif est_nav < avg_5 * 0.99 and est_pct < -0.3:
            return "估值回落至 5 日均线下方，建议控制仓位或定投平滑成本。"

    if est_pct > 1.0:
        return "今日盘中估值表现强势，切勿盲目追高，建议逢回踩分批布局。"
    elif est_pct < -1.0:
        return "今日盘中回调明显，若长期逻辑未变可小额定投低吸。"
    return "近期净值窄幅震荡整理，建议维持底仓耐心持有。"
