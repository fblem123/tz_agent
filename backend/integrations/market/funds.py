"""
天天基金 API + 东方财富基金净值/流向封装
"""
import asyncio
import json
from math import isfinite
import re
from typing import Dict, List, Optional

import aiohttp

from features.telemetry.metrics import event
from shared.assets.codes import normalize_fund_code
from integrations.http_client import TTLCache, get_http_session

_fund_cache = TTLCache(default_ttl=5.0, max_size=512)
_history_cache = TTLCache(default_ttl=120.0, max_size=256)

_HEADERS = {
    "Referer": "https://fund.eastmoney.com/",
}

_TENCENT_HEADERS = {
    "Referer": "https://finance.qq.com/",
}


def _optional_float(value) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("--", "-", "null", "None"):
        return None
    try:
        parsed = float(text)
        return parsed if isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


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
        nav = _optional_float(parts[5])
        if nav is None or nav <= 0:
            return None

        history = await fetch_fund_history(norm, 2)
        nav_date = parts[8].strip()
        if re.fullmatch(r"\d{8}", nav_date):
            nav_date = f"{nav_date[:4]}-{nav_date[4:6]}-{nav_date[6:]}"
        # A return is only paired with the NAV for the same date.
        matching = next((i for i, row in enumerate(history) if row["date"] == nav_date), None)
        latest = history[matching] if matching is not None else {}
        previous = history[matching + 1] if matching is not None and matching + 1 < len(history) else {}
        data = {
            "code": norm,
            "name": parts[1].strip(),
            "nav_date": nav_date,
            "nav": nav,
            "est_nav": nav,
            "est_change_pct": latest.get("change_pct"),
            "previous_nav_date": previous.get("date"),
            "previous_nav": previous.get("nav"),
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
        history = []
        for item in lst:
            if not isinstance(item, dict):
                continue
            nav = _optional_float(item.get("DWJZ"))
            if nav is None or nav < 0:
                continue
            history.append({
                "date": item.get("FSRQ"),
                "nav": nav,
                "acc_nav": _optional_float(item.get("LJJZ")),
                "change_pct": _optional_float(item.get("JZZZL")),
            })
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
