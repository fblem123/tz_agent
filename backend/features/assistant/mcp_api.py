"""Short-lived read-only access for a workspace's local MCP host."""
import asyncio
import hashlib
import hmac
import re
import time
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from database import WORKSPACE_ISOLATION, workspace_id
from features.workspace.session import session_key
from features.assistant.portfolio import PortfolioError, query_portfolio
from features.assistant.schemas import QueryIntent

router = APIRouter(tags=["mcp"])
TOKEN_TTL_SECONDS = 3600


def sign_token(key, payload):
    return hmac.new(key.encode(), f"workspace-mcp:{payload}".encode(), hashlib.sha256).hexdigest()


@router.post("/api/mcp/token")
def create_mcp_token():
    identity, key = workspace_id.get(), session_key()
    if not WORKSPACE_ISOLATION or not identity or not key:
        raise HTTPException(403, "MCP 需要已登录的独立工作台。")
    expires = int(time.time()) + TOKEN_TTL_SECONDS
    payload = f"{identity}.{expires}"
    token = f"{payload}.{sign_token(key, payload)}"
    return JSONResponse({"token": token, "expires_at": expires}, headers={"Cache-Control": "no-store"})


def verify_token(authorization):
    key = session_key()
    if not WORKSPACE_ISOLATION or not key:
        return None
    match = re.fullmatch(r"Bearer ([0-9a-f]{64})\.([0-9]{10,12})\.([0-9a-f]{64})", authorization)
    if match:
        identity, expires, signature = match.groups()
        if int(expires) > time.time() and hmac.compare_digest(signature, sign_token(key, f"{identity}.{expires}")):
            return identity
    return None


@router.get("/mcp/portfolio")
async def portfolio_tool(
    request: Request, operation: Literal["top_weights", "missing_quotes", "industry_summary"],
    limit: int = Query(default=5, ge=1, le=20), authorization: str = Header(default=""),
):
    identity = verify_token(authorization)
    if not identity:
        raise HTTPException(401, "MCP 访问令牌无效或已过期。")
    request.scope["telemetry_actor"] = f"workspace:{identity[:16]}"
    intent = QueryIntent(operation=operation, limit=limit if operation == "top_weights" else None,
                         explanation_focus="answer")
    token = workspace_id.set(identity)
    try:
        async with asyncio.timeout(15), request.app.state.mcp_slots:
            result = await query_portfolio(intent, identity, request.app.state.assistant_industries)
    except TimeoutError:
        raise HTTPException(504, "MCP 查询超时。") from None
    except PortfolioError as exc:
        raise HTTPException(409, str(exc)) from None
    except SQLAlchemyError:
        raise HTTPException(503, "MCP 暂时无法读取工作台。") from None
    finally:
        workspace_id.reset(token)
    fields = {"type", "code", "name", "value", "weight_pct", "industry", "holdings",
              "unvalued_count", "quote_source", "quote_time", "quote_status", "missing_fields"}
    result["rows"] = [{field: value for field, value in row.items() if field in fields} for row in result["rows"]]
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
