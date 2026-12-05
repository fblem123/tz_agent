"""Low-volume external diagnostics using public symbols and a synthetic prompt."""
import asyncio
import json
from time import monotonic

from aiohttp import ClientSession
from pydantic import BaseModel

from integrations.http_client import TTLCache, close_http_client, init_http_client
from integrations.market import funds, stocks
from integrations.model.providers import configured_generator
from shared.generation import GenerationRequest


class ProbeAnswer(BaseModel):
    answer: str


async def sample(label, count, call, success):
    for index in range(count):
        started = monotonic()
        try:
            result = await call()
            outcome = "ok" if success(result) else "missing"
        except Exception as error:
            outcome = type(error).__name__
        print(json.dumps({"upstream": label, "sample": index + 1, "outcome": outcome,
                          "ms": round((monotonic() - started) * 1000, 2)}), flush=True)


async def main():
    await init_http_client()

    async def stock_quote():
        stocks._quote_cache = TTLCache()
        return await stocks.fetch_market_indices()

    async def fund_quote():
        funds._history_cache = TTLCache()
        funds._fund_cache = TTLCache()
        return await funds.fetch_fund("018124")

    try:
        await sample("stock_indices_4_cache_miss", 12, stock_quote, lambda data: len(data) == 4)
        await sample("fund_1_nav_and_history_cache_miss", 12, fund_quote, lambda data: bool(data and data.get("nav")))
        async with ClientSession() as client:
            model, config_error = configured_generator(client)
            if model is None:
                print(json.dumps({"upstream": "model", "outcome": "unconfigured"}))
                return
            request = GenerationRequest('返回 JSON，answer 的值为 ok。', '连通性测试', ProbeAnswer, "perf_probe", 64)
            await sample("model_structured_output", 5, lambda: model.generate(request), lambda data: data.answer.lower() == "ok")
    finally:
        await close_http_client()


if __name__ == "__main__":
    asyncio.run(main())
