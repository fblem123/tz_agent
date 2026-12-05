"""Internal HTTP entry point. This process does not import the ledger database."""
import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
import logging
import os

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from integrations.http_client import close_http_client, init_http_client
from market_service.contract import MAX_KEYS, Operation, Query, QueryResult
from market_service.service import MarketService
from market_service.storage import Storage

logger = logging.getLogger(__name__)


def scheduled_queries():
    yield Query(operation=Operation.INDICES)
    for operation, variable in ((Operation.STOCKS, "MARKET_STOCK_CODES"), (Operation.FUNDS, "MARKET_FUND_CODES")):
        codes = [code.strip() for code in os.getenv(variable, "").split(",") if code.strip()]
        for index in range(0, len(codes), MAX_KEYS):
            yield Query(operation=operation, keys=codes[index:index + MAX_KEYS])


async def collect_periodically(service, queries, interval):
    next_expiry = datetime.now(timezone.utc)
    while True:
        for result in await asyncio.gather(*(service.query(query) for query in queries), return_exceptions=True):
            if isinstance(result, Exception):
                logger.warning("market scheduled refresh failed: %s", type(result).__name__)
        now = datetime.now(timezone.utc)
        if now >= next_expiry:
            try:
                await service.storage.expire(now - timedelta(days=7))
                next_expiry = now + timedelta(hours=1)
            except SQLAlchemyError:
                logger.warning("market retention cleanup deferred")
        await asyncio.sleep(interval)


def create_app(storage=None, *, collector=None, schedule=True):
    @asynccontextmanager
    async def lifespan(app):
        store = storage or Storage(os.environ["MARKET_DATABASE_URL"], os.environ["MARKET_REDIS_URL"])
        worker = None
        try:
            await store.start()
            await init_http_client()
            app.state.market = MarketService(store, **({"collector": collector} if collector else {}))
            if schedule:
                interval = float(os.getenv("MARKET_POLL_SECONDS", "30"))
                if not 5 <= interval <= 3600:
                    raise ValueError("MARKET_POLL_SECONDS must be between 5 and 3600")
                worker = asyncio.create_task(collect_periodically(app.state.market, list(scheduled_queries()), interval))
            yield
        finally:
            if worker:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
            await close_http_client()
            await store.close()

    app = FastAPI(title="智仓行情服务", version="1.0", lifespan=lifespan)

    @app.get("/ready")
    async def ready(request: Request):
        try:
            await request.app.state.market.storage.ready()
        except SQLAlchemyError as error:
            raise HTTPException(503, "market storage unavailable") from error
        return {"status": "ready"}

    @app.post("/v1/query", response_model=QueryResult)
    async def query(body: Query, request: Request):
        try:
            return await request.app.state.market.query(body)
        except SQLAlchemyError as error:
            raise HTTPException(503, "market storage unavailable") from error

    return app


app = create_app()
