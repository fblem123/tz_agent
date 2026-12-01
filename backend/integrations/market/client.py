"""Single market gateway for the FastAPI ledger, preserving its public payloads."""
import os
import logging

from integrations.market import funds, stocks
from integrations.market.batch import fetch_batch
from shared.assets.codes import normalize_fund_code, normalize_stock_code

logger = logging.getLogger(__name__)


def read_mode():
    value = os.getenv("MARKET_READ_MODE", "service" if service_url() else "legacy").strip().lower()
    return value if value in {"legacy", "shadow", "selective", "service"} else "service"


def _selected(codes, asset_type):
    normalize = normalize_stock_code if asset_type == "stock" else normalize_fund_code
    if read_mode() != "selective":
        return sorted({normalize(code) for code in codes if normalize(code)})
    selected = {normalize(code) for code in os.getenv("MARKET_SERVICE_CODES", "").split(",") if normalize(code)}
    return sorted({normalize(code) for code in codes if normalize(code) in selected})


def _log_differences(asset_type, legacy, service):
    fields = (("code", "price", "prev_close", "quote_time", "trading_date", "currency", "price_basis")
              if asset_type == "stock" else ("code", "nav", "nav_date", "previous_nav", "previous_nav_date", "data_type"))
    for code, old in legacy.items():
        new = service.get(code)
        if not new:
            logger.info("market shadow missing asset_type=%s code=%s", asset_type, code)
            continue
        differences = {field: {"legacy": old.get(field), "service": new.get(field)}
                       for field in fields if old.get(field) != new.get(field)}
        if differences:
            logger.info("market shadow difference asset_type=%s code=%s values=%s", asset_type, code, differences)


def service_url():
    return os.getenv("MARKET_SERVICE_URL", "").rstrip("/")


async def fetch_stocks(codes):
    mode = read_mode()
    selected = _selected(codes, "stock")
    if mode == "legacy" or not service_url():
        return await stocks.fetch_stocks(codes)
    remote = await fetch_batch("stock", selected)
    remote = {key: value for key, value in remote.items() if key in selected}
    if mode == "service":
        return remote
    if mode == "selective":
        legacy = await stocks.fetch_stocks([code for code in codes if normalize_stock_code(code) not in set(selected)])
        legacy.update(remote)
        return legacy
    legacy = await stocks.fetch_stocks(codes)
    _log_differences("stock", legacy, remote)
    return legacy


async def fetch_stock(code):
    normalized = normalize_stock_code(code)
    return (await fetch_stocks([code])).get(normalized)


async def fetch_funds(codes):
    mode = read_mode()
    selected = _selected(codes, "fund")
    if mode == "legacy" or not service_url():
        return await funds.fetch_funds(codes)
    remote = await fetch_batch("fund", selected)
    remote = {key: value for key, value in remote.items() if key in selected}
    if mode == "service":
        return remote
    if mode == "selective":
        legacy = await funds.fetch_funds([code for code in codes if normalize_fund_code(code) not in set(selected)])
        legacy.update(remote)
        return legacy
    legacy = await funds.fetch_funds(codes)
    _log_differences("fund", legacy, remote)
    return legacy


async def fetch_fund(code):
    normalized = normalize_fund_code(code)
    return (await fetch_funds([code])).get(normalized)


async def fetch_market_indices():
    if read_mode() == "legacy" or not service_url():
        return await stocks.fetch_market_indices()
    codes = ["sh000001", "sz399001", "sz399006", "sh000300"]
    data = await fetch_stocks(codes)
    return [{"code": code, "name": data.get(code, {}).get("name", code),
             "price": data.get(code, {}).get("price"), "change": data.get(code, {}).get("change"),
             "change_pct": data.get(code, {}).get("change_pct"),
             "quote_status": data.get(code, {}).get("quote_status", "missing"),
             "quote_time": data.get(code, {}).get("quote_time"), "trading_date": data.get(code, {}).get("trading_date"),
             "source": data.get(code, {}).get("source")} for code in codes]


async def search_stock(keyword):
    return await stocks.search_stock(keyword)


async def search_fund(keyword):
    return await funds.search_fund(keyword)


async def get_stock_kline(code, days=65):
    return await stocks.get_stock_kline(code, days)


async def fetch_fund_history(code, page_size=20):
    return await funds.fetch_fund_history(code, page_size)


async def fetch_fund_flow(code):
    return await funds.fetch_fund_flow(code)


async def get_eastmoney_stocks(*, page=1, page_size=200):
    return await stocks.get_eastmoney_stocks(page=page, page_size=page_size)
