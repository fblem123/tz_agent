"""Session endpoints called by the authenticated workspace gateway."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from database import WORKSPACE_ISOLATION, initialize_workspace, workspace_id
from services.workspace_accounts import open_account

router = APIRouter(prefix="/internal", include_in_schema=False)
COOKIE = "tz_workspace_session"
SESSION_TTL = 8 * 60 * 60


def secret():
    value = os.getenv("WORKSPACE_SESSION_SECRET", "")
    return value if len(value) >= 32 and value.isascii() else None


def sign(key, payload):
    return hmac.new(key.encode(), f"workspace:{payload}".encode(), hashlib.sha256).hexdigest()


def issue_session(key, identity=None, *, redirect=False):
    payload = f"{int(time.time()) + SESSION_TTL}.{secrets.token_hex(16)}"
    if identity:
        payload = f"{identity}.{payload}"
    headers = {"Cache-Control": "no-store"}
    response = (RedirectResponse("/portfolio", status_code=303, headers=headers) if redirect else
                Response(status_code=204, headers=headers))
    response.set_cookie(COOKIE, f"{payload}.{sign(key, payload)}", max_age=SESSION_TTL,
                        httponly=True, secure=True, samesite="strict", path="/")
    return response


@router.api_route("/workspace-login", methods=["GET", "POST"])
def login(request: Request, x_tzagent_login_secret: str = Header(default=""),
          x_tzagent_workspace_user: str = Header(default="")):
    key = secret()
    if not key or not hmac.compare_digest(x_tzagent_login_secret.encode(), key.encode()):
        raise HTTPException(status_code=403, detail="Workspace login required")
    identity = None
    if WORKSPACE_ISOLATION:
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}", x_tzagent_workspace_user):
            raise HTTPException(status_code=403, detail="Workspace identity required")
        identity = hashlib.sha256(x_tzagent_workspace_user.encode()).hexdigest()
        initialize_workspace(identity)
    return issue_session(key, identity, redirect=request.method == "GET")


@router.post("/workspace/login/account")
@router.post("/workspace/login/register")
async def account(request: Request, x_tzagent_login_secret: str = Header(default=""),
                  x_tzagent_auth_client: str = Header(default="")):
    key = secret()
    if not WORKSPACE_ISOLATION or not key or not hmac.compare_digest(x_tzagent_login_secret.encode(), key.encode()):
        raise HTTPException(403, "账号入口不可用。")
    if not x_tzagent_auth_client or len(x_tzagent_auth_client) > 64:
        raise HTTPException(403, "账号入口不可用。")
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise HTTPException(415, "请使用 JSON 格式。")
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > 4096:
                    raise HTTPException(413, "请求内容过长。")
                body.extend(chunk)
    except (TimeoutError, ClientDisconnect):
        raise HTTPException(408, "请求未在限定时间内提交。") from None
    try:
        data = json.loads(body)
        username, password = data["username"], data["password"]
    except (ValueError, TypeError, KeyError):
        raise HTTPException(422, "请填写有效的用户名和密码。") from None
    register = request.url.path.endswith("/register")
    username = username.strip().lower() if isinstance(username, str) else ""
    if (not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", username) or not isinstance(password, str)
        or not 1 <= len(password) <= 128 or (register and len(password) < 12)):
        raise HTTPException(422, "用户名需为 3 至 32 位字母、数字或点、下划线、连字符，注册密码至少 12 个字符。")
    try:
        password.encode()
    except UnicodeEncodeError:
        raise HTTPException(422, "密码包含无效字符。") from None
    identity = await run_in_threadpool(open_account, username, password, x_tzagent_auth_client, register)
    return issue_session(key, identity)


def session_identity(request):
    key = secret()
    cookie = request.cookies.get(COOKIE, "")
    if key and cookie.isascii() and len(cookie) <= 200:
        parts = cookie.split(".")
        expected = 4 if WORKSPACE_ISOLATION else 3
        if len(parts) == expected:
            identity = parts[0] if WORKSPACE_ISOLATION else "owner"
            expires, nonce, signature = parts[-3:]
            if expires.isdecimal() and len(nonce) == 32 and int(expires) > time.time():
                if WORKSPACE_ISOLATION and not re.fullmatch(r"[0-9a-f]{64}", identity):
                    return None
                if hmac.compare_digest(signature, sign(key, ".".join(parts[:-1]))):
                    return identity
    return None


def session_nonce(request):
    return request.cookies.get(COOKIE, "").split(".")[-2]


@router.get("/workspace-auth")
def authenticate(request: Request):
    if session_identity(request):
        return Response(status_code=204)
    raise HTTPException(status_code=403, detail="Workspace login required")


def logout():
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict", path="/")
    return response


class WorkspaceScope:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if not WORKSPACE_ISOLATION or scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        request = Request(scope)
        identity = session_identity(request)
        if not identity:
            response = JSONResponse({"detail": "请先登录个人工作台。"}, status_code=403)
            return await response(scope, receive, send)
        nonce = session_nonce(request)
        if scope["path"] != "/api/access" and not hmac.compare_digest(
            request.headers.get("x-workspace-session", "").encode(), nonce.encode(),
        ):
            response = JSONResponse({"detail": "工作台会话已更换，请重新加载页面。"}, status_code=409)
            return await response(scope, receive, send)
        scope["workspace_nonce"] = nonce
        scope["telemetry_actor"] = f"workspace:{identity[:16]}"
        token = workspace_id.set(identity)
        try:
            await self.app(scope, receive, send)
        finally:
            workspace_id.reset(token)
