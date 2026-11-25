"""Session endpoints called by the authenticated workspace gateway."""
import hashlib
import hmac
import os
import re
import secrets
import time

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from database import WORKSPACE_ISOLATION, initialize_workspace, workspace_id

router = APIRouter(prefix="/internal", include_in_schema=False)
COOKIE = "tz_workspace_session"
SESSION_TTL = 8 * 60 * 60


def secret():
    value = os.getenv("WORKSPACE_SESSION_SECRET", "")
    return value if len(value) >= 32 and value.isascii() else None


def sign(key, payload):
    return hmac.new(key.encode(), f"workspace:{payload}".encode(), hashlib.sha256).hexdigest()


@router.api_route("/workspace-login", methods=["GET", "POST"])
def login(request: Request, x_tzagent_login_secret: str = Header(default=""),
          x_tzagent_workspace_user: str = Header(default="")):
    key = secret()
    if not key or not hmac.compare_digest(x_tzagent_login_secret.encode(), key.encode()):
        raise HTTPException(status_code=403, detail="Workspace login required")
    payload = f"{int(time.time()) + SESSION_TTL}.{secrets.token_hex(16)}"
    if WORKSPACE_ISOLATION:
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}", x_tzagent_workspace_user):
            raise HTTPException(status_code=403, detail="Workspace identity required")
        identity = hashlib.sha256(x_tzagent_workspace_user.encode()).hexdigest()
        initialize_workspace(identity)
        payload = f"{identity}.{payload}"
    headers = {"Cache-Control": "no-store"}
    response = (Response(status_code=204, headers=headers) if request.method == "POST" else
                RedirectResponse("/portfolio", status_code=303, headers=headers))
    response.set_cookie(COOKIE, f"{payload}.{sign(key, payload)}", max_age=SESSION_TTL,
                        httponly=True, secure=True, samesite="strict", path="/")
    return response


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
