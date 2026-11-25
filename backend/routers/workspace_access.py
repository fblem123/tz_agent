"""Session endpoints called by the authenticated workspace gateway."""
import hashlib
import hmac
import os
import secrets
import time

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

router = APIRouter(prefix="/internal", include_in_schema=False)
COOKIE = "tz_workspace_session"
SESSION_TTL = 8 * 60 * 60


def secret():
    value = os.getenv("WORKSPACE_SESSION_SECRET", "")
    return value if len(value) >= 32 and value.isascii() else None


def sign(key, payload):
    return hmac.new(key.encode(), f"workspace:{payload}".encode(), hashlib.sha256).hexdigest()


@router.get("/workspace-login")
def login(x_tzagent_login_secret: str = Header(default="")):
    key = secret()
    if not key or not hmac.compare_digest(x_tzagent_login_secret.encode(), key.encode()):
        raise HTTPException(status_code=403, detail="Workspace login required")
    payload = f"{int(time.time()) + SESSION_TTL}.{secrets.token_hex(16)}"
    response = RedirectResponse("/portfolio", status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(COOKIE, f"{payload}.{sign(key, payload)}", max_age=SESSION_TTL,
                        httponly=True, secure=True, samesite="strict", path="/")
    return response


@router.get("/workspace-auth")
def authenticate(request: Request):
    key = secret()
    cookie = request.cookies.get(COOKIE, "")
    if key and cookie.isascii() and len(cookie) <= 128:
        parts = cookie.split(".")
        if len(parts) == 3:
            expires, nonce, signature = parts
            if expires.isdecimal() and len(nonce) == 32 and int(expires) > time.time():
                if hmac.compare_digest(signature, sign(key, f"{expires}.{nonce}")):
                    return Response(status_code=204)
    raise HTTPException(status_code=403, detail="Workspace login required")
