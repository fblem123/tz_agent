import asyncio
from contextlib import asynccontextmanager
import aiohttp
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from shared.errors import ApplicationError

from database import check_database, init_db, workspace_id
from features.assistant import api as assistant, knowledge_api as assistant_knowledge, mcp_api as mcp_access
from features.market import api as market
from features.portfolio import api as portfolio
from features.strategy import api as strategy
from features.telemetry import api as internal_telemetry
from features.transactions import api as transactions
from features.watchlist import api as watchlist
from features.workspace import api as workspace_access
from features.workspace.session import session_key, sign
from integrations.model.embeddings import validate_configuration as validate_embedding_configuration
from integrations.model.providers import configured_generator
from features.assistant.portfolio import load_industries
from integrations.http_client import close_http_client, init_http_client
from features.telemetry.repository import UsageStore
from features.telemetry.metrics import RequestTelemetry


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_embedding_configuration()
    init_db()
    await init_http_client()
    try:
        app.state.assistant_industries = load_industries()
        app.state.mcp_slots = asyncio.Semaphore(4)
        async with aiohttp.ClientSession() as model_http:
            app.state.assistant_model, app.state.assistant_config_error = configured_generator(model_http)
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

@app.exception_handler(ApplicationError)
async def use_case_error(_request: Request, error: ApplicationError):
    body = {"detail": error.detail}
    if error.code:
        body["code"] = error.code
    return JSONResponse(body, status_code=error.status_code)


app.add_middleware(workspace_access.WorkspaceScope)
app.add_middleware(RequestTelemetry)

app.include_router(internal_telemetry.router)
app.include_router(workspace_access.router)
app.add_api_route("/api/logout", workspace_access.logout, methods=["POST"], status_code=204)
app.include_router(market.router)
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


@app.get("/ready")
async def ready(request: Request):
    # Reuse an outstanding probe if callers time out while a connection is opening.
    state = request.app.state
    probe = getattr(state, "database_probe", None)
    if probe is None or probe.done():
        probe = state.database_probe = asyncio.create_task(asyncio.to_thread(check_database))
    try:
        async with asyncio.timeout(2):
            available = await asyncio.shield(probe)
    except TimeoutError:
        available = False
    return JSONResponse(
        {"status": "ready" if available else "not_ready", "database": "ok" if available else "unavailable"},
        status_code=200 if available else 503, headers={"Cache-Control": "no-store"},
    )


@app.get("/api/access")
def access(request: Request):
    result = {"authenticated": True}
    if nonce := request.scope.get("workspace_nonce"):
        result["workspace_session"] = nonce
        if key := session_key():
            result["trade_retry_scope"] = sign(key, f"trade-retry:{workspace_id.get()}")
    return result
