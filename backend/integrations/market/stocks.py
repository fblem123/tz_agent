"""
腾讯股票 API（GBK编码）+ 东方财富行情 API
"""
import json
import os
import re
from datetime import date, timedelta
from math import isfinite
from typing import Any, Dict, List, Optional

import aiohttp

from features.telemetry.metrics import event
from shared.assets.codes import normalize_stock_code
from integrations.http_client import TTLCache, get_http_session

_quote_cache = TTLCache(default_ttl=5.0, max_size=1024)
_kline_cache = TTLCache(default_ttl=60.0, max_size=256)
_screen_cache = TTLCache(default_ttl=15.0, max_size=64)

_EASTMONEY_HEADERS = {
    "Referer": "https://quote.eastmoney.com/",
}

_TENCENT_HEADERS = {
    "Referer": "https://finance.qq.com/",
}


class KlineSeries(list):
    """List of OHLCV bars preserving whether Tencent returned qfq or raw data."""

    def __init__(self, items=(), *, adjust: str | None = None):
        super().__init__(items)
        self.adjust = adjust


def _safe_float(parts: List[str], idx: int) -> Optional[float]:
    try:
        if len(parts) <= idx or not parts[idx]:
            return None
        v = float(parts[idx])
        if not isfinite(v) or v <= 0:
            return None
        return v
    except (TypeError, ValueError):
        return None


def _parse_one(code: str, payload: str) -> Optional[Dict[str, Any]]:
    parts = payload.split("~")
    if len(parts) < 35:
        return None
    try:
        price = float(parts[3]) if parts[3] else 0.0
        prev_close = float(parts[4]) if parts[4] else 0.0
        change = round(price - prev_close, 3) if price and prev_close else 0.0
        change_pct = round(change / prev_close * 100, 2) if price and prev_close else 0.0
        total_cap = _safe_float(parts, 45)
        circ_cap = _safe_float(parts, 44)
        quote = {
            "code": code,
            "name": parts[1].strip(),
            "quote_time": parts[30].strip() or None,
            "price": price,
            "prev_close": prev_close,
            "open": float(parts[5]) if parts[5] else 0.0,
            "high": float(parts[33]) if len(parts) > 33 and parts[33] else 0.0,
            "low": float(parts[34]) if len(parts) > 34 and parts[34] else 0.0,
            "volume": int(float(parts[36])) if len(parts) > 36 and parts[36] else 0,
            "amount": float(parts[37]) if len(parts) > 37 and parts[37] else 0.0,
            "change": change,
            "change_pct": change_pct,
            "turnover": float(parts[38]) if len(parts) > 38 and parts[38] else 0.0,
            "pe": _safe_float(parts, 39),
            "pb": _safe_float(parts, 46),
            "market_cap": total_cap if total_cap is not None else circ_cap,
            "vol_ratio": _safe_float(parts, 49),
        }
        if any(isinstance(value, float) and not isfinite(value) for value in quote.values()):
            return None
        return quote
    except (ValueError, OverflowError):
        return None


async def fetch_stocks(codes: List[str]) -> Dict[str, Dict]:
    if not codes:
        return {}

    norm_map: Dict[str, List[str]] = {}
    for raw_code in codes:
        norm = normalize_stock_code(raw_code)
        if norm:
            norm_map.setdefault(norm, []).append(raw_code)

    result: Dict[str, Dict] = {}
    to_fetch: List[str] = []
    for norm_code in norm_map:
        cached = _quote_cache.get(f"s:{norm_code}")
        if cached is not None:
            result[norm_code] = cached
            for orig in norm_map[norm_code]:
                result[orig] = cached
        else:
            to_fetch.append(norm_code)

    if not to_fetch:
        return result

    session = await get_http_session()
    # 单批上限200（URL约1.8KB）：代理环境下每条新建连接约5s，批次越少越快
    for i in range(0, len(to_fetch), 200):
        batch = to_fetch[i: i + 200]
        batch_set = set(batch)
        url = "http://qt.gtimg.cn/q=" + ",".join(batch)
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
            except Exception as e:
                if attempt == 1:
                    event("market_upstream_error", error_type=type(e).__name__)
        if raw is None:
            continue
        text = raw.decode("gbk", errors="replace")
        for line in text.strip().splitlines():
            m = re.match(r'\s*v_([a-zA-Z0-9_]+)="([^"]*)"', line)
            if not m:
                continue
            var_code = m.group(1).lower()
            if var_code not in batch_set:
                continue
            data = _parse_one(var_code, m.group(2))
            if data:
                _quote_cache.set(f"s:{var_code}", data)
                result[var_code] = data
                for orig in norm_map.get(var_code, []):
                    result[orig] = data

    return result


async def fetch_stock(code: str) -> Optional[Dict]:
    norm = normalize_stock_code(code)
    if not norm:
        return None
    res = await fetch_stocks([norm])
    return res.get(norm)


async def search_stock(keyword: str) -> List[Dict]:
    """通过东方财富搜索股票（支持沪深北及场内ETF，自动转义查询参数）"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    # HTTPS 会被东财按客户端指纹路由到错误的搜索服务，HTTP 明文接口返回正常 JSON
    url = "http://searchapi.eastmoney.com/api/suggest/get"
    search_token = os.getenv("EASTMONEY_SEARCH_TOKEN", "").strip()
    params = {
        "type": "14",
        "input": kw,
        "count": "12",
    }
    if search_token:
        params["token"] = search_token
    try:
        session = await get_http_session()
        async with session.get(
            url,
            params=params,
            headers=_EASTMONEY_HEADERS,
            timeout=aiohttp.ClientTimeout(total=8),
        ) as resp:
            data = await resp.json(content_type=None)

        results = []
        seen = set()
        items = (data or {}).get("QuotationCodeTable", {}).get("Data") or []
        for item in items:
            market = str(item.get("MktNum", ""))
            code_raw = str(item.get("Code", "")).strip()
            name = str(item.get("Name", "")).strip()
            if not code_raw or not name:
                continue
            if market == "1":
                full_code = f"sh{code_raw}"
            elif market == "0":
                full_code = f"sz{code_raw}"
            elif market == "2" or code_raw.startswith(("4", "8", "92")):
                full_code = f"bj{code_raw}"
            else:
                full_code = normalize_stock_code(code_raw)
            if not full_code.startswith(("sh", "sz", "bj")) or full_code in seen:
                continue
            seen.add(full_code)
            results.append({"code": full_code, "name": name})
        return results
    except Exception as e:
        event("market_upstream_error", error_type=type(e).__name__)
        return []


async def get_stock_kline(code: str, days: int = 65) -> List[Dict]:
    """获取股票近N日K线数据（腾讯前复权日K线API，volume单位：手）"""
    norm = normalize_stock_code(code)
    if not norm:
        return []

    cache_key = f"kline:{norm}:{days}"
    cached = _kline_cache.get(cache_key)
    if cached is not None:
        return cached

    end = date.today().strftime("%Y-%m-%d")
    start = (date.today() - timedelta(days=int(days * 2.2))).strftime("%Y-%m-%d")
    url = "http://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    params = {
        "_var": "kline_dayqfq",
        "param": f"{norm},day,{start},{end},{days},qfq",
    }
    try:
        session = await get_http_session()
        async with session.get(
            url,
            params=params,
            headers=_TENCENT_HEADERS,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            text = await resp.text(encoding="utf-8", errors="replace")

        idx = text.find("=")
        if idx < 0:
            return []
        obj = json.loads(text[idx + 1:])
        top = obj.get("data", obj)
        if not isinstance(top, dict):
            return []
        raw = top.get(norm, {})
        if not isinstance(raw, dict):
            return []
        qfq_bars = raw.get("qfqday")
        raw_bars = raw.get("day")
        bars = qfq_bars or raw_bars or []
        adjust = "qfq" if qfq_bars else ("raw" if raw_bars else None)
        result = KlineSeries(adjust=adjust)
        for b in bars[-days:]:
            if len(b) >= 6:
                try:
                    bar = {
                        "date": b[0],
                        "open": float(b[1]),
                        "close": float(b[2]),
                        "high": float(b[3]),
                        "low": float(b[4]),
                        "volume": float(b[5]),
                    }
                except (TypeError, ValueError):
                    continue
                if all(isinstance(v, str) or isfinite(v) for v in bar.values()):
                    result.append(bar)
        _kline_cache.set(cache_key, result)
        return result
    except Exception as e:
        event("market_upstream_error", error_type=type(e).__name__)
        return []


async def fetch_market_indices() -> List[Dict]:
    """获取沪深四大核心指数实时行情（上证、深成、创业板、沪深300）"""
    index_codes = ["sh000001", "sz399001", "sz399006", "sh000300"]
    quotes = await fetch_stocks(index_codes)
    out = []
    for c in index_codes:
        q = quotes.get(c)
        if q:
            out.append({
                "code": c,
                "name": q.get("name", c),
                "price": q.get("price", 0),
                "change": q.get("change", 0),
                "change_pct": q.get("change_pct", 0),
                "amount": q.get("amount", 0),
                "high": q.get("high", 0),
                "low": q.get("low", 0),
                "prev_close": q.get("prev_close", 0),
            })
    return out


async def get_eastmoney_stocks(*, page: int = 1, page_size: int = 200) -> List[Dict]:
    """东方财富沪深京行情（含 ROE、量比、主力净流入）。"""
    cache_key = f"em:p{page}:s{page_size}"
    items = _screen_cache.get(cache_key)
    if items is None:
        fields = "f2,f3,f5,f6,f8,f9,f10,f12,f14,f20,f23,f37,f62"
        url = "https://push2.eastmoney.com/api/qt/clist/get"
        clist_ut = os.getenv("EASTMONEY_CLIST_UT", "").strip()
        params = {
            "pn": str(page),
            "pz": str(page_size),
            "po": "1",
            "np": "1",
            "fltt": "2",
            "invt": "2",
            "fid": "f20",  # 按总市值降序优先覆盖核心标的
            "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
            "fields": fields,
        }
        if clist_ut:
            params["ut"] = clist_ut
        try:
            session = await get_http_session()
            data = None
            # 上游偶发断连，重试一次再降级
            for attempt in range(2):
                try:
                    async with session.get(
                        url,
                        params=params,
                        headers=_EASTMONEY_HEADERS,
                        timeout=aiohttp.ClientTimeout(total=5),
                    ) as resp:
                        data = await resp.json(content_type=None)
                    break
                except Exception:
                    if attempt == 1:
                        raise
            raw_diff = ((data or {}).get("data") or {}).get("diff") or []
            items = list(raw_diff.values()) if isinstance(raw_diff, dict) else list(raw_diff)
            if items:
                _screen_cache.set(cache_key, items)
        except Exception as e:
            event("market_upstream_error", error_type=type(e).__name__)
            return []

    result = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item = {key: None if isinstance(value, float) and not isfinite(value) else value
                for key, value in item.items()}
        price = item.get("f2")
        change_pct = item.get("f3")
        volume = item.get("f5")
        amount = item.get("f6")
        turnover = item.get("f8")
        pe = item.get("f9")
        vol_ratio = item.get("f10")
        code = str(item.get("f12", "")).strip()
        name = str(item.get("f14", "")).strip()
        total_cap = item.get("f20")
        pb = item.get("f23")
        roe = item.get("f37")
        net_inflow_raw = item.get("f62")

        if not code or not name or not isinstance(price, (int, float)) or price <= 0:
            continue

        pe_val = pe if isinstance(pe, (int, float)) and pe > 0 else None
        pb_val = pb if isinstance(pb, (int, float)) and pb > 0 else None
        roe_val = round(float(roe), 2) if isinstance(roe, (int, float)) else None
        cp_val = float(change_pct) if isinstance(change_pct, (int, float)) else 0.0
        to_val = float(turnover) if isinstance(turnover, (int, float)) else 0.0
        vr_val = round(float(vol_ratio), 2) if isinstance(vol_ratio, (int, float)) and vol_ratio > 0 else None
        cap_yi = round(float(total_cap) / 1e8, 2) if isinstance(total_cap, (int, float)) and total_cap > 0 else 0.0
        inflow_yi = round(float(net_inflow_raw) / 1e8, 2) if isinstance(net_inflow_raw, (int, float)) else None

        result.append({
            "code": normalize_stock_code(code),
            "name": name,
            "price": price,
            "change_pct": cp_val,
            "pe": pe_val,
            "pb": pb_val,
            "roe": roe_val,
            "market_cap": cap_yi or None,
            "turnover": to_val,
            "vol_ratio": vr_val,
            "net_inflow": inflow_yi,
            "volume": volume if isinstance(volume, (int, float)) else 0,
            "amount": round(float(amount) / 1e4, 2) if isinstance(amount, (int, float)) else 0,
        })
    return result
