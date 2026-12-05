"""Bearer-protected endpoints intentionally absent from the frontend proxy."""
import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy.exc import SQLAlchemyError

from features.telemetry.repository import integer_env

router = APIRouter(prefix="/internal", include_in_schema=False)


def guard(authorization: str = Header(default="")):
    token = os.getenv("OBS_METRICS_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(404, "Not found")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Unauthorized")


@router.get("/metrics", dependencies=[Depends(guard)])
async def metrics():
    return Response(content=generate_latest(), headers={
        "Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store",
    })


@router.get("/status", dependencies=[Depends(guard)])
async def internal_status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    values = {}
    ledger = request.app.state.model_usage
    try:
        values["model_usage_utc_day"] = await ledger.totals() if ledger else None
        values["daily_limit_micro_usd"] = integer_env("MODEL_DAILY_LIMIT_MICRO_USD")
        values["daily_warning_micro_usd"] = integer_env("MODEL_DAILY_WARN_MICRO_USD")
    except (SQLAlchemyError, ValueError):
        values["model_usage_utc_day"] = None
    return values
