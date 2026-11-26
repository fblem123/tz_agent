import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import ClientDisconnect

from database import WORKSPACE_ISOLATION, workspace_id
from services.assistant_knowledge import answer_question, retrieve
from services.assistant_history import conversation_turns, list_conversations, save_turn
from services.model_transport import ModelBudgetError, ModelError
from services.observability import SSE_EVENTS, mark_owner
from services.assistant_portfolio import PortfolioError, query_portfolio

router = APIRouter(prefix="/api/assistant", tags=["assistant"])
COOKIE = "portfolio_assistant_session"
SESSION_TTL = 3600
REQUEST_TIMEOUT = 45
MAX_BODY_BYTES = 8192


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_token: Annotated[str, StringConstraints(min_length=32, max_length=256)]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    conversation_id: UUID | None = None
    mode: Literal["portfolio", "knowledge"] = "portfolio"


async def _body(request: Request, schema, *, max_bytes=MAX_BODY_BYTES):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "请使用 application/json。")
    try:
        async with asyncio.timeout(5):
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > max_bytes:
                    raise HTTPException(413, "请求内容过长。")
                body.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(499, "客户端已断开。") from None
    except TimeoutError:
        raise HTTPException(408, "读取请求超时。") from None
    try:
        return schema.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "请求字段无效或超出长度限制。") from None


def _owner_token():
    token = os.getenv("AI_OWNER_ACCESS_TOKEN", "")
    return token.encode() if 32 <= len(token) <= 256 else None


def _sign(token, payload):
    return hmac.new(token, f"portfolio-assistant:{payload}".encode(), hashlib.sha256).hexdigest()


def require_owner(request: Request):
    if WORKSPACE_ISOLATION:
        if identity := workspace_id.get():
            return identity
        raise HTTPException(401, "请先登录个人工作台。")
    token = _owner_token()
    session = request.cookies.get(COOKIE, "")
    if token and len(session) < 150 and session.isascii():
        try:
            identity, expires, nonce, signature = session.split(".")
            payload = ".".join((identity, expires, nonce))
            if identity == "owner" and int(expires) > time.time() and hmac.compare_digest(signature, _sign(token, payload)):
                mark_owner(request)
                return identity
        except ValueError:
            pass
    raise HTTPException(401, "请先建立账本所有者会话。")


async def owner_dependency(request: Request):
    return require_owner(request)


@router.get("/status")
def status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        require_owner(request)
        authenticated = True
    except HTTPException:
        authenticated = False
    result = {
        "model_configured": request.app.state.assistant_model is not None,
        "session_configured": WORKSPACE_ISOLATION or _owner_token() is not None,
        "authenticated": authenticated,
    }
    if WORKSPACE_ISOLATION:
        result["mcp_enabled"] = authenticated
    return result


@router.post("/session", status_code=204)
async def create_session(request: Request):
    if WORKSPACE_ISOLATION:
        require_owner(request)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    token = _owner_token()
    if not token:
        raise HTTPException(503, "未配置账本所有者访问令牌。")
    body = await _body(request, SessionRequest)
    if not hmac.compare_digest(body.access_token.encode(), token):
        raise HTTPException(401, "访问令牌无效。")
    mark_owner(request)
    payload = f"owner.{int(time.time()) + SESSION_TTL}.{secrets.token_hex(16)}"
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        COOKIE, f"{payload}.{_sign(token, payload)}", max_age=SESSION_TTL,
        httponly=True, samesite="strict", secure=os.getenv("AI_SESSION_SECURE", "true") != "false",
        path="/api/assistant",
    )
    return response


def _event(kind, payload):
    if kind in {"error", "done", "unavailable"}:
        SSE_EVENTS.labels(kind).inc()
    return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False, allow_nan=False)}\n\n"


@router.get("/conversations")
def conversations(response: Response, _: str = Depends(owner_dependency)):
    response.headers["Cache-Control"] = "no-store"
    return list_conversations()


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: UUID, response: Response, _: str = Depends(owner_dependency)):
    response.headers["Cache-Control"] = "no-store"
    turns = conversation_turns(conversation_id)
    if not turns:
        raise HTTPException(404, "未找到此会话。")
    return turns


@router.post("/query", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
async def query(request: Request, owner: str = Depends(owner_dependency)):
    body = await _body(request, Question)
    model = request.app.state.assistant_model

    async def stream():
        knowledge_mode = body.mode == "knowledge"
        yield _event("status", {"message": "正在检索资料。" if knowledge_mode else "正在理解问题并查询持仓。"})
        try:
            if model is None:
                yield _event("error", {"code": "model_unconfigured", "message": "模型未配置，请联系管理员填写服务地址、模型名和凭据。"})
                return
            async with asyncio.timeout(REQUEST_TIMEOUT):
                if knowledge_mode:
                    sources = await asyncio.to_thread(retrieve, body.question)
                    result = await answer_question(model, body.question, sources)
                else:
                    intent = await model.intent(body.question)
                    result = await query_portfolio(intent, owner, request.app.state.assistant_industries)
            if body.conversation_id is not None:
                turn_id = await asyncio.to_thread(save_turn, body.conversation_id, body.question, result)
                result = {**result, "turn_id": turn_id}
            yield _event("result", result)
        except asyncio.CancelledError:
            # Starlette cancels the streaming task on an ASGI disconnect.
            raise
        except TimeoutError:
            yield _event("error", {"code": "request_timeout", "message": "查询超时，请重试。"})
            return
        except ModelBudgetError as exc:
            yield _event("error", {"code": "model_budget", "message": str(exc)})
            return
        except ModelError:
            yield _event("error", {"code": "model_failed", "message": "模型调用失败，请检查服务配置及对 JSON Schema 输出的支持。"})
            return
        except PortfolioError as exc:
            yield _event("error", {"code": "portfolio_limit", "message": str(exc)})
            return
        except SQLAlchemyError:
            yield _event("error", {"code": "portfolio_failed", "message": "读取资料失败，请重试。" if knowledge_mode else "持仓读取失败，请重试。"})
            return
        yield _event("done", {})

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no",
    })
