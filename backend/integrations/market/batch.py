"""Adapter from the internal market-data contract to the ledger quote shape."""
import os
from datetime import datetime
from decimal import Decimal, InvalidOperation

import aiohttp

from integrations.http_client import get_http_session
from shared.assets.codes import normalize_fund_code, normalize_stock_code


def _internal_token():
    token_file = os.getenv("MARKET_INTERNAL_TOKEN_FILE")
    if token_file:
        try:
            with open(token_file, encoding="utf-8") as secret:
                return secret.read().rstrip("\r\n")
        except OSError:
            return ""
    return os.getenv("MARKET_INTERNAL_TOKEN", "")


def _aliases(asset_type, codes):
    normalize = normalize_stock_code if asset_type == "stock" else normalize_fund_code
    result = {}
    for code in codes:
        if normalized := normalize(code):
            result.setdefault(normalized, set()).update((normalized, code))
    return normalize, result


def _number(value):
    try:
        number = Decimal(str(value))
        return float(number) if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return None


def _adapt(asset_type, code, item):
    key = "quote" if asset_type == "stock" else "nav"
    record = dict(item.get(key) or {})
    status = item.get("status", "missing")
    record["service_status"] = status
    normalized_status = {
        "recent": "available", "available": "available", "expired": "stale",
        "unverified": "unverified", "incomplete": "incomplete", "invalid": "invalid",
        "date_mismatch": "date_mismatch", "missing": "missing",
    }.get(status, "missing")
    record["quote_status"] = normalized_status
    canonical = record.get("canonical") or {}
    dates = canonical.get("dates") or {}
    record["source"] = record.get("source") or canonical.get("source")
    record["record_id"] = record.get("record_id")
    if asset_type == "stock":
        quote = canonical.get("quote") or {}
        for field in ("price", "prev_close"):
            exact = quote.get(field)
            if exact is not None:
                record[field + "_decimal"] = str(exact)
                record[field] = _number(exact)
        record["code"] = code
        record["asset_type"] = "stock"
        record["market"] = (canonical.get("asset") or {}).get("market") or code[:2]
        record["currency"] = quote.get("currency")
        record["price_basis"] = quote.get("price_basis")
        record["quote_time_iso"] = dates.get("quote_time") or record.get("quote_time")
        if record["quote_time_iso"]:
            try:
                stamp = datetime.fromisoformat(record["quote_time_iso"])
                record["quote_time"] = stamp.strftime("%Y%m%d%H%M%S")
            except (TypeError, ValueError):
                record["quote_time"] = None
        record["trading_date"] = dates.get("trading_date") or record.get("trading_date")
        record["collected_at"] = dates.get("collected_at") or record.get("collected_at")
        price, previous = record.get("price"), record.get("prev_close")
        if price is not None and previous is not None:
            record["change"] = price - previous
            record["change_pct"] = (price - previous) / previous * 100 if previous else None
    else:
        nav = canonical.get("nav") or {}
        exact = nav.get("unit_nav")
        if exact is not None:
            record["nav_decimal"] = str(exact)
            record["nav"] = _number(exact)
        previous = nav.get("previous_nav")
        if previous is not None:
            record["previous_nav_decimal"] = str(previous)
            record["previous_nav"] = _number(previous)
        record["data_type"] = nav.get("data_type") or record.get("data_type")
        record["nav_date"] = dates.get("nav_date") or record.get("nav_date")
        record["previous_nav_date"] = dates.get("previous_nav_date") or record.get("previous_nav_date")
        if record.get("data_type") != "official_nav":
            record["quote_status"] = "invalid"
    record["integrity"] = record.get("integrity") or {"complete": False, "missing_fields": [key]}
    return record


async def fetch_batch(asset_type, codes, *, nav_date=None, scope=None, universe_codes=None):
    normalize, aliases = _aliases(asset_type, codes)
    requested = sorted(aliases)
    if not requested:
        return {}
    base = os.getenv("MARKET_SERVICE_URL", "").strip().rstrip("/")
    if not base:
        return {alias: {"quote_status": "unavailable", "service_status": "unavailable",
                        "integrity": {"complete": False, "missing_fields": ["service_url"]}}
                for values in aliases.values() for alias in values}
    path = "quotes" if asset_type == "stock" else "fund-navs"
    body = {"codes": requested}
    if nav_date:
        body["nav_date"] = nav_date
    if scope:
        body.update(scope=scope, universe_codes=sorted({normalize(code) for code in (universe_codes or codes)} - {""}))
    try:
        session = await get_http_session()
        async with session.post(
            f"{base}/internal/v1/{path}/batch", json=body,
            headers={"Authorization": f"Bearer {_internal_token()}"},
            timeout=aiohttp.ClientTimeout(total=8, connect=2),
        ) as response:
            response.raise_for_status()
            payload = await response.json()
        if payload.get("contract_version") != "1" or not isinstance(payload.get("items"), dict):
            raise ValueError("unsupported market contract")
        result = {}
        for code in requested:
            item = payload["items"].get(code) or {"status": "missing"}
            adapted = _adapt(asset_type, code, item)
            adapted["refresh_job_id"] = payload.get("refresh_job_id")
            adapted["refresh_unavailable"] = payload.get("refresh_unavailable", False)
            for alias in aliases[code]:
                result[alias] = adapted
        return result
    except (aiohttp.ClientError, TimeoutError, ValueError, TypeError):
        return {alias: {"code": code, "quote_status": "unavailable", "service_status": "unavailable",
                        "integrity": {"complete": False, "missing_fields": ["market_service"]}}
                for code, values in aliases.items() for alias in values}
