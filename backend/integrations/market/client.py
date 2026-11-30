"""Single market gateway for the FastAPI ledger, preserving its public payloads."""
import os

import aiohttp
from pydantic import ValidationError

from features.telemetry.metrics import event
from integrations.http_client import get_http_session
from integrations.market import funds, stocks
from market_service.contract import MAX_KEYS, Operation, Query, QueryResult, Quotes


def service_url():
    return os.getenv("MARKET_SERVICE_URL", "").rstrip("/")


async def remote(query: Query) -> QueryResult:
    try:
        session = await get_http_session()
        async with session.post(f"{service_url()}/v1/query", json=query.model_dump(mode="json"),
                                timeout=aiohttp.ClientTimeout(total=20, connect=3)) as response:
            response.raise_for_status()
            return QueryResult.model_validate(await response.json())
    except (aiohttp.ClientError, TimeoutError, ValidationError, ValueError) as error:
        event("market_upstream_error", error_type=type(error).__name__)
        return QueryResult(records={}, stale=[], missing=query.keys or ["result"])


async def quotes(operation, codes):
    aliases = {}
    normalize = Quotes[operation]
    for code in codes:
        if canonical := normalize(code):
            aliases.setdefault(canonical, []).append(code)
    records = {}
    keys = list(aliases)
    for offset in range(0, len(keys), MAX_KEYS):
        result = await remote(Query(operation=operation, keys=keys[offset:offset + MAX_KEYS]))
        for key, snapshot in result.records.items():
            if key in aliases and isinstance(snapshot.value, dict):
                records[key] = snapshot.value
                for alias in aliases[key]:
                    records[alias] = snapshot.value
    return records


async def result(operation, default, *, keys=None, **parameters):
    try:
        query = Query(operation=operation, keys=keys or [], **parameters)
    except ValidationError:
        return default
    snapshot = (await remote(query)).records.get("result")
    return snapshot.value if snapshot is not None and isinstance(snapshot.value, type(default)) else default


async def fetch_stocks(codes):
    return await quotes(Operation.STOCKS, codes) if service_url() else await stocks.fetch_stocks(codes)


async def fetch_stock(code):
    if not service_url():
        return await stocks.fetch_stock(code)
    return (await fetch_stocks([code])).get(code)


async def fetch_funds(codes):
    return await quotes(Operation.FUNDS, codes) if service_url() else await funds.fetch_funds(codes)


async def fetch_fund(code):
    if not service_url():
        return await funds.fetch_fund(code)
    return (await fetch_funds([code])).get(code)


async def fetch_market_indices():
    return await result(Operation.INDICES, []) if service_url() else await stocks.fetch_market_indices()


async def search_stock(keyword):
    if not service_url():
        return await stocks.search_stock(keyword)
    return await result(Operation.STOCK_SEARCH, [], keys=[keyword])


async def search_fund(keyword):
    if not service_url():
        return await funds.search_fund(keyword)
    return await result(Operation.FUND_SEARCH, [], keys=[keyword])


async def get_stock_kline(code, days=65):
    if not service_url():
        return await stocks.get_stock_kline(code, days)
    return await result(Operation.KLINE, [], keys=[code], limit=days)


async def fetch_fund_history(code, page_size=20):
    if not service_url():
        return await funds.fetch_fund_history(code, page_size)
    return await result(Operation.FUND_HISTORY, [], keys=[code], limit=page_size)


async def fetch_fund_flow(code):
    if not service_url():
        return await funds.fetch_fund_flow(code)
    return await result(Operation.FUND_FLOW, {}, keys=[code])


async def get_eastmoney_stocks(*, page=1, page_size=200):
    if not service_url():
        return await stocks.get_eastmoney_stocks(page=page, page_size=page_size)
    return await result(Operation.SCREEN, [], page=page, limit=page_size)
