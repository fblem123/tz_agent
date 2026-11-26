import asyncio
from contextlib import asynccontextmanager
import aiohttp
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from database import init_db
from routers import assistant, assistant_knowledge, internal_telemetry, mcp_access, portfolio, strategy, transactions, watchlist, workspace_access
from services.assistant_model import ModelAdapter, ModelConfig
from services.assistant_portfolio import load_industries
from services.codes import normalize_fund_code, normalize_stock_code
from services.fund import fetch_fund
from services.http_client import close_http_client, init_http_client
from services.market import fetch_market_indices, fetch_stock
from services.model_usage import UsageStore
from services.observability import RequestTelemetry


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    await init_http_client()
    try:
        config = ModelConfig.load()
        app.state.assistant_industries = load_industries()
        app.state.mcp_slots = asyncio.Semaphore(4)
        async with aiohttp.ClientSession() as model_http:
            app.state.assistant_model = ModelAdapter(config, model_http) if config else None
            telemetry = UsageStore.load()
            app.state.model_usage = telemetry
            try:
                yield
            finally:
                if telemetry:
                    await telemetry.db.dispose()
    finally:
        await close_http_client()


app = FastAPI(title="智仓 Pro · 投资决策平台 API", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(workspace_access.WorkspaceScope)
app.add_middleware(RequestTelemetry)

app.include_router(internal_telemetry.router)
app.include_router(workspace_access.router)
app.add_api_route("/api/logout", workspace_access.logout, methods=["POST"], status_code=204)
app.include_router(portfolio.router)
app.include_router(assistant.router)
app.include_router(assistant_knowledge.router)
app.include_router(mcp_access.router)
app.include_router(transactions.router)
app.include_router(strategy.router)
app.include_router(watchlist.router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/access")
def access(request: Request):
    result = {"authenticated": True}
    if nonce := request.scope.get("workspace_nonce"):
        result["workspace_session"] = nonce
    return result


@app.get("/api/market/indices")
async def get_indices():
    return await fetch_market_indices()


@app.get("/api/market/stock/{code}")
async def get_stock(code: str):
    data = await fetch_stock(normalize_stock_code(code))
    if not data:
        raise HTTPException(404, "未获取到对应股票行情")
    return data


@app.get("/api/market/fund/{code}")
async def get_fund(code: str):
    data = await fetch_fund(normalize_fund_code(code))
    if not data:
        raise HTTPException(404, "未获取到对应基金估值")
    return data
