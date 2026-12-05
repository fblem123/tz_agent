"""Client for the independently deployed market data service."""
import os
import logging
from decimal import Decimal, InvalidOperation

import aiohttp
from services.codes import normalize_fund_code, normalize_stock_code

from services.http_client import get_http_session

logger = logging.getLogger(__name__)


def read_mode() -> str:
    mode = os.getenv("MARKET_READ_MODE", "shadow").strip().lower()
    return mode if mode in {"legacy", "shadow", "selective", "service"} else "service"


def service_codes(codes: list[str], asset_type: str) -> list[str]:
    mode = read_mode()
    if mode == "legacy":
        return []
    normalizer = normalize_stock_code if asset_type == "stock" else normalize_fund_code
    if mode != "selective":
        return sorted({normalized for code in codes if (normalized := normalizer(code))})
    selected = {
        normalizer(code)
        for code in os.getenv("MARKET_SERVICE_CODES", "").split(",")
        if code.strip()
    }
    return sorted({normalizer(code) for code in codes if normalizer(code) in selected} - {""})


def _base_url() -> str | None:
    value = os.getenv("MARKET_SERVICE_URL", "").strip().rstrip("/")
    return value or None


async def get_quote_batch(
    asset_type: str,
    codes: list[str],
    nav_date: str | None = None,
    scope: str | None = None,
    universe_codes: list[str] | None = None,
):
    base_url = _base_url()
    normalizer = normalize_stock_code if asset_type == "stock" else normalize_fund_code
    aliases = {}
    for code in codes:
        normalized = normalizer(code)
        if normalized:
            aliases.setdefault(normalized, {normalized}).add(code)
    requested_codes = service_codes(codes, asset_type)
    if read_mode() == "legacy" or (not requested_codes and not scope):
        return None
    if not base_url and read_mode() == "shadow":
        return None
    try:
        if not base_url:
            raise ValueError("MARKET_SERVICE_URL is required for service reads")
        session = await get_http_session()
        async with session.post(
            f"{base_url}/internal/v1/{'quotes' if asset_type == 'stock' else 'fund-navs'}/batch",
            json={"codes": requested_codes,
                  **({"universe_codes": codes if universe_codes is None else universe_codes} if scope else {}),
                  **({"nav_date": nav_date} if nav_date else {}),
                  **({"scope": scope} if scope else {})}, headers=_headers(),
            timeout=aiohttp.ClientTimeout(total=15),
        ) as response:
            response.raise_for_status()
            payload = await response.json()
            if payload.get("contract_version") != "1" or not isinstance(payload.get("items"), dict):
                raise ValueError("unsupported market data contract")
            key = "quote" if asset_type == "stock" else "nav"
            items = {}
            for normalized in requested_codes:
                item = payload["items"].get(normalized) or {}
                status = item.get("status", "missing")
                quote = dict(item.get(key) or {})
                quote["service_status"] = status
                quote["quote_status"] = {
                    "recent": "recent", "expired": "stale", "missing": "missing", "invalid": "invalid",
                    "incomplete": "incomplete", "unverified": "unverified",
                    "date_mismatch": "date_mismatch", "available": "available",
                }.get(status, "missing")
                quote["refresh_job_id"] = payload.get("refresh_job_id")
                quote["refresh_unavailable"] = payload.get("refresh_unavailable", False)
                if item.get("integrity") is not None:
                    quote["integrity"] = item["integrity"]
                canonical = quote.get("canonical", {})
                if asset_type == "stock":
                    values = canonical.get("quote", {})
                    for field in ("price", "prev_close"):
                        exact = values.get(field)
                        if exact is not None:
                            quote[field + "_decimal"] = str(exact)
                            try:
                                quote[field] = float(Decimal(str(exact)))
                            except (InvalidOperation, ValueError, OverflowError):
                                quote["quote_status"] = "invalid"
                    quote["currency"] = quote.get("currency") or values.get("currency")
                    quote["price_basis"] = quote.get("price_basis") or values.get("price_basis")
                    quote["market"] = quote.get("market") or canonical.get("asset", {}).get("market")
                    quote["asset_type"] = "stock"
                    quote["code"] = normalized
                    dates = canonical.get("dates", {})
                    quote.setdefault("quote_time", dates.get("quote_time"))
                    quote.setdefault("trading_date", dates.get("trading_date"))
                    quote.setdefault("collected_at", dates.get("collected_at"))
                    quote.setdefault("source", canonical.get("source"))
                    if quote.get("price") is not None and quote.get("prev_close") is not None:
                        quote["change"] = quote["price"] - quote["prev_close"]
                        quote["change_pct"] = (
                            (quote["price"] - quote["prev_close"]) / quote["prev_close"] * 100
                            if quote["prev_close"] else None
                        )
                else:
                    values = canonical.get("nav", {})
                    exact = values.get("unit_nav")
                    if exact is not None:
                        quote["nav_decimal"] = str(exact)
                        try:
                            quote["nav"] = float(Decimal(str(exact)))
                        except (InvalidOperation, ValueError, OverflowError):
                            quote["quote_status"] = "invalid"
                    quote["code"] = normalized
                    quote["data_type"] = values.get("data_type", quote.get("data_type"))
                    dates = canonical.get("dates", {})
                    quote.setdefault("nav_date", dates.get("nav_date"))
                    quote.setdefault("previous_nav_date", dates.get("previous_nav_date"))
                    quote.setdefault("source", canonical.get("source"))
                    if quote.get("data_type") != "official_nav":
                        quote["quote_status"] = "invalid"
                for alias in aliases.get(normalized, (normalized,)):
                    items[alias] = quote
            return items
    except (aiohttp.ClientError, TimeoutError, ValueError):
        normalizer = normalize_stock_code if asset_type == "stock" else normalize_fund_code
        return {
            normalized: {"code": normalized, "quote_status": "missing",
                         "service_status": "unavailable", "integrity": {"complete": False}}
            for code in requested_codes if (normalized := normalizer(code))
        }


async def get_quote(asset_type: str, code: str):
    result = await get_quote_batch(asset_type, [code])
    if result is None:
        return None
    normalizer = normalize_stock_code if asset_type == "stock" else normalize_fund_code
    return result.get(normalizer(code))


async def get_indices():
    quotes = await get_quote_batch("stock", ["sh000001", "sz399001", "sz399006", "sh000300"])
    if quotes is None:
        return None
    return [
        {"code": code, "name": quote.get("name", code), "price": quote.get("price"),
         "change": quote.get("change"), "change_pct": quote.get("change_pct"),
         "quote_status": quote.get("quote_status", "missing"),
         "trading_date": quote.get("trading_date"), "quote_time": quote.get("quote_time"),
         "source": quote.get("source"), "integrity": quote.get("integrity")}
        for code, quote in quotes.items()
    ]


def log_shadow_differences(asset_type: str, legacy: dict, service: dict) -> None:
    for code, old_value in legacy.items():
        new_value = service.get(code)
        if not new_value:
            logger.info("market shadow missing service value asset_type=%s code=%s", asset_type, code)
            continue
        fields = ("code", "currency", "price", "prev_close", "trading_date", "quote_time", "price_basis") if asset_type == "stock" else (
            "nav", "nav_date", "previous_nav", "data_type"
        )
        differences = {
            field: {"legacy": old_value.get(field), "service": new_value.get(field)}
            for field in fields if old_value.get(field) != new_value.get(field)
        }
        if differences:
            logger.info("market shadow difference asset_type=%s code=%s values=%s", asset_type, code, differences)


def _headers():
    token = os.getenv("MARKET_INTERNAL_TOKEN", "")
    return {"Authorization": f"Bearer {token}"} if token else {}
