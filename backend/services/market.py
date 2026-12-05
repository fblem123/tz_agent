"""
腾讯股票 API（GBK编码）+ 东方财富行情 API
"""
import asyncio
import json
import os
import re
from datetime import date, datetime, timedelta
import math
from typing import Any, Dict, List, Optional

import aiohttp

from services.quote_dates import SHANGHAI, stock_status
from services.codes import normalize_stock_code
from services.http_client import TTLCache, coalesce_requests, get_http_session, read_market_cache, write_market_cache

_quote_cache = TTLCache(default_ttl=5.0, max_size=1024)
_kline_cache = TTLCache(default_ttl=60.0, max_size=256)
_screen_cache = TTLCache(default_ttl=15.0, max_size=64)

_EASTMONEY_HEADERS = {
    "Referer": "https://quote.eastmoney.com/",
}

_TENCENT_HEADERS = {
    "Referer": "https://finance.qq.com/",
}


def _safe_float(parts: List[str], idx: int, positive_only: bool = True) -> Optional[float]:
    try:
        if len(parts) <= idx or not parts[idx]:
            return None
        v = float(parts[idx])
        if positive_only and v <= 0:
            return None
        return v
    except (TypeError, ValueError):
        return None


def _parse_one(code: str, payload: str) -> Optional[Dict[str, Any]]:
    parts = payload.split("~")
    if len(parts) < 35 or parts[2].strip() != code[2:]:
        return None
    try:
        price = float(parts[3])
        prev_close = float(parts[4])
        if not all(math.isfinite(v) and v >= 0 for v in (price, prev_close)):
            return None
        quote_time = None
        for stamp, fmt in ((parts[30], "%Y%m%d%H%M%S"), (f"{parts[30]} {parts[31]}", "%Y-%m-%d %H:%M:%S")):
            try:
                quote_time = datetime.strptime(stamp, fmt).replace(tzinfo=SHANGHAI).isoformat()
                break
            except ValueError:
                continue
        change = round(price - prev_close, 3)
        change_pct = round((price - prev_close) / prev_close * 100, 2) if prev_close else None
        total_cap = _safe_float(parts, 45)
        circ_cap = _safe_float(parts, 44)
        result = {
            "code": code,
            "quote_time": quote_time,
            "trading_date": quote_time[:10] if quote_time else None,
            "source": "tencent", "currency": "USD" if code.startswith("sh900") else "HKD" if code.startswith("sz200") else "CNY",
            "price_basis": "raw", "data_type": "realtime_quote",
            "name": parts[1].strip(),
            "price": price,
            "prev_close": prev_close,
            "price_decimal": parts[3],
            "prev_close_decimal": parts[4],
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
        status = stock_status(result)
        result["quote_status"] = "stale" if status == "expired" else status
        return result
    except Exception:
        return None


async def fetch_stocks(codes: List[str], scope: Optional[str] = None, universe_codes=None) -> Dict[str, Dict]:
    from services.market_client import get_quote_batch, log_shadow_differences, read_mode, service_codes

    remote = await get_quote_batch("stock", codes, scope=scope, universe_codes=universe_codes)
    mode = read_mode()
    selected_codes = service_codes(codes, "stock")
    if remote is not None and mode == "service":
        return remote
    if remote is not None and mode == "selective":
        selected = set(selected_codes)
        legacy = await _fetch_stocks_legacy([code for code in codes if normalize_stock_code(code) not in selected])
        legacy.update(remote)
        return legacy
    legacy = await _fetch_stocks_legacy(codes)
    if remote is not None and mode == "shadow":
        log_shadow_differences("stock", legacy, remote)
    return legacy


async def _fetch_stocks_legacy(codes: List[str]) -> Dict[str, Dict]:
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

    to_fetch.sort()
    for i in range(0, len(to_fetch), 200):
        quotes = await _fetch_stock_batch(tuple(to_fetch[i:i + 200]))
        for code, data in quotes.items():
            result[code] = data
            for orig in norm_map[code]:
                result[orig] = data

    return result


@coalesce_requests
async def _fetch_stock_batch(batch: tuple[str, ...]) -> Dict[str, Dict]:
    batch_set = set(batch)
    url = "http://qt.gtimg.cn/q=" + ",".join(batch)
    session = await get_http_session()
    for attempt in range(2):
        try:
            async with session.get(
                url, headers=_TENCENT_HEADERS, timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                raw = await resp.read()
            break
        except (aiohttp.ClientError, TimeoutError) as error:
            if attempt == 1:
                print(f"[market] fetch error {batch[:3]}...: {error}")
                return {}
            await asyncio.sleep(0.5)

    result = {}
    for line in raw.decode("gbk", errors="replace").strip().splitlines():
        match = re.match(r'\s*v_([a-zA-Z0-9_]+)="([^"]*)"', line)
        if match:
            code = match.group(1).lower()
            if code in batch_set:
                data = _parse_one(code, match.group(2))
                if data:
                    _quote_cache.set(f"s:{code}", data)
                    result[code] = data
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
        print(f"[market] search error: {e}")
        return []


@coalesce_requests
async def get_stock_kline(code: str, days: int = 65) -> List[Dict]:
    """获取股票近N日K线数据（腾讯前复权日K线API，volume单位：手）"""
    norm = normalize_stock_code(code)
    if not norm:
        return []

    cache_key = f"kline:{norm}:{days}"
    cached = await read_market_cache(_kline_cache, cache_key)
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
        bars = raw.get("qfqday") or raw.get("day") or []
        result = []
        for b in bars[-days:]:
            if len(b) >= 6:
                result.append({
                    "date": b[0],
                    "open": float(b[1]),
                    "close": float(b[2]),
                    "high": float(b[3]),
                    "low": float(b[4]),
                    "volume": float(b[5]),
                })
        await write_market_cache(_kline_cache, cache_key, result)
        return result
    except Exception as e:
        print(f"[market] kline error {norm}: {e}")
        return []


def _moving_avg(values: List[float], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    for i in range(len(values)):
        if i + 1 < window:
            out.append(None)
        else:
            out.append(round(sum(values[i - window + 1: i + 1]) / window, 3))
    return out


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


async def analyze_stock(code: str, days: int = 60) -> Dict:
    """股票深度分析：行情 + 多周期K线(含MA5/10/20与成交量) + 信号指标 + 操作建议"""
    norm = normalize_stock_code(code)
    window_len = max(20, min(200, int(days or 60)))
    fetch_len = window_len + 25
    stock, kline = await asyncio.gather(
        fetch_stock(norm),
        get_stock_kline(norm, fetch_len),
    )
    if not stock:
        return {}

    price = stock.get("price", 0) or 0
    change_pct = stock.get("change_pct", 0) or 0
    turnover = stock.get("turnover", 0) or 0
    pe = stock.get("pe")
    pb = stock.get("pb")
    vol_ratio = stock.get("vol_ratio")
    amount = stock.get("amount", 0) or 0  # 万元
    volume = stock.get("volume", 0) or 0  # 手

    # 估算今日主力净流入（amount 单位万元，按涨跌方向及量能估算）
    sign = 1 if change_pct >= 0 else -1
    intensity = min(0.35, max(0.12, abs(change_pct) * 0.06 + 0.12))
    today_flow_wan = amount * intensity * sign
    today_flow_yi = round(today_flow_wan / 10000, 2)

    # 近5日K线 主力净流入累计估算（注意 K 线 volume 单位为“手=100股”）
    five_day_flow_yi = 0.0
    if len(kline) >= 5:
        for i in range(len(kline) - 5, len(kline)):
            bar = kline[i]
            prev_c = kline[i - 1]["close"] if i > 0 else bar["open"]
            bar_chg = (bar["close"] - prev_c) / prev_c * 100 if prev_c else 0
            bar_sign = 1 if bar_chg >= 0 else -1
            bar_intensity = min(0.35, max(0.12, abs(bar_chg) * 0.06 + 0.12))
            bar_amount_yuan = bar["volume"] * 100.0 * bar["close"]
            five_day_flow_yi += bar_amount_yuan * bar_sign * bar_intensity / 1e8
        five_day_flow_yi = round(five_day_flow_yi, 2)

    # 计算 MA5 / MA10 / MA20 均线并按请求周期截取
    closes = [b["close"] for b in kline]
    ma5_all = _moving_avg(closes, 5)
    ma10_all = _moving_avg(closes, 10)
    ma20_all = _moving_avg(closes, 20)

    # 综合评分（0-100）
    score = 50
    if pe and pe > 0:
        if pe < 15:
            score += 18
        elif pe < 25:
            score += 10
        elif pe < 40:
            score += 4
        elif pe > 80:
            score -= 12
    if pb and pb > 0:
        if pb < 1.5:
            score += 12
        elif pb < 3:
            score += 6
        elif pb > 6:
            score -= 8
    if 0 < change_pct <= 3:
        score += 8
    elif change_pct > 3:
        score += 4
    elif change_pct < -3:
        score -= 8
    elif change_pct < 0:
        score -= 3
    if 1 <= turnover <= 5:
        score += 6
    elif turnover > 10:
        score -= 5
    if today_flow_yi > 0:
        score += 5
    elif today_flow_yi < -0.5:
        score -= 5
    if ma5_all and ma20_all and ma5_all[-1] and ma20_all[-1]:
        if price >= ma5_all[-1] >= ma20_all[-1]:
            score += 5
        elif price < ma20_all[-1]:
            score -= 4
    score = max(0, min(100, round(score)))

    # 建议仓位
    if score >= 75:
        position = 70
        suggestion = "估值与趋势共振良好，建议积极配置，止损位可设于 MA20 或近期支撑位下方 2-3%。"
    elif score >= 60:
        position = 50
        suggestion = "基本面稳健、量价配合尚可，可建立标准仓位，结合 5 日均线跟踪趋势。"
    elif score >= 45:
        position = 30
        suggestion = "多空博弈震荡阶段，建议轻仓观察，等待放量突破均线压制后再行加仓。"
    else:
        position = 0
        suggestion = "短期趋势或估值指标偏弱，建议暂缓介入，耐心等待企稳信号。"

    # 信号指标（严格遵循 A 股红涨/净流入为红、绿跌/净流出为绿语义）
    signals = []
    flow_color = "red" if today_flow_yi >= 0 else "green"
    flow_label = "净流入" if today_flow_yi >= 0 else "净流出"
    signals.append({
        "label": f"主力今日{flow_label}",
        "value": f"{'+' if today_flow_yi >= 0 else '-'}{abs(today_flow_yi):.2f}亿",
        "color": flow_color,
    })
    flow5_color = "red" if five_day_flow_yi >= 0 else "green"
    flow5_label = "净流入" if five_day_flow_yi >= 0 else "净流出"
    signals.append({
        "label": f"近5日主力{flow5_label}",
        "value": f"{'+' if five_day_flow_yi >= 0 else '-'}{abs(five_day_flow_yi):.2f}亿",
        "color": flow5_color,
    })
    if abs(change_pct) <= 0.5:
        signals.append({"label": "价格走势", "value": f"横盘震荡 ({change_pct:+.2f}%)", "color": "gray"})
    elif change_pct > 0:
        signals.append({"label": "价格走势", "value": f"多头走强 (+{change_pct:.2f}%)", "color": "red"})
    else:
        signals.append({"label": "价格走势", "value": f"回调走弱 ({change_pct:.2f}%)", "color": "green"})

    if turnover < 1:
        signals.append({"label": "换手活跃度", "value": f"{turnover:.2f}% · 缩量低迷", "color": "gray"})
    elif turnover <= 5:
        signals.append({"label": "换手活跃度", "value": f"{turnover:.2f}% · 温和健康", "color": "blue"})
    else:
        signals.append({"label": "换手活跃度", "value": f"{turnover:.2f}% · 交投活跃", "color": "orange"})

    if pe:
        if pe < 15:
            signals.append({"label": "PE 估值分位", "value": f"{pe:.1f}x · 偏低估", "color": "red"})
        elif pe < 30:
            signals.append({"label": "PE 估值分位", "value": f"{pe:.1f}x · 合理区间", "color": "blue"})
        else:
            signals.append({"label": "PE 估值分位", "value": f"{pe:.1f}x · 估值偏高", "color": "orange"})

    return {
        "code": norm,
        "name": stock.get("name", ""),
        "price": price,
        "prev_close": stock.get("prev_close", 0),
        "open": stock.get("open", 0),
        "high": stock.get("high", 0),
        "low": stock.get("low", 0),
        "change": stock.get("change", 0),
        "change_pct": change_pct,
        "turnover": turnover,
        "vol_ratio": vol_ratio,
        "pe": pe,
        "pb": pb,
        "market_cap": stock.get("market_cap"),
        "amount": amount,
        "volume": volume,
        "score": score,
        "position": position,
        "today_flow": today_flow_yi,
        "five_day_flow": five_day_flow_yi,
        "suggestion": suggestion,
        "signals": signals,
        "kline": kline[-window_len:],
        "ma5": ma5_all[-window_len:],
        "ma10": ma10_all[-window_len:],
        "ma20": ma20_all[-window_len:],
    }


@coalesce_requests
async def get_eastmoney_stocks(
    pe_max: Optional[float] = None,
    pb_max: Optional[float] = None,
    roe_min: Optional[float] = None,
    change_min: Optional[float] = None,
    change_max: Optional[float] = None,
    market_cap_min: Optional[float] = None,
    market_cap_max: Optional[float] = None,
    turnover_min: Optional[float] = None,
    turnover_max: Optional[float] = None,
    page: int = 1,
    page_size: int = 200,
) -> List[Dict]:
    """东方财富沪深京行情筛选接口（含真实 ROE、量比、主力净流入）"""
    cache_key = f"em:p{page}:s{page_size}"
    items = await read_market_cache(_screen_cache, cache_key)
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
                await write_market_cache(_screen_cache, cache_key, items)
        except Exception as e:
            print(f"[market] eastmoney clist fallback trigger: {e}")
            return []

    result = []
    for item in items:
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

        if pe_max is not None and (pe_val is None or pe_val > pe_max):
            continue
        if pb_max is not None and (pb_val is None or pb_val > pb_max):
            continue
        if roe_min is not None and (roe_val is None or roe_val < roe_min):
            continue
        if change_min is not None and cp_val < change_min:
            continue
        if change_max is not None and cp_val > change_max:
            continue
        if market_cap_min is not None and cap_yi < market_cap_min:
            continue
        if market_cap_max is not None and cap_yi > market_cap_max:
            continue
        if turnover_min is not None and to_val < turnover_min:
            continue
        if turnover_max is not None and to_val > turnover_max:
            continue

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
