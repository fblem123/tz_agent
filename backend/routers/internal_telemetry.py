"""Bearer-protected endpoints intentionally absent from the frontend proxy."""
import asyncio
import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from services.model_usage import integer_env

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


async def task_counts(store, *, research=False):
    if not store or (research and not store.available):
        return None
    if research:
        statement = """
            SELECT count(*) FILTER (WHERE status IN ('queued','uploading','deleting')) AS queued,
                   count(*) FILTER (WHERE status = 'processing') AS running,
                   count(*) FILTER (WHERE status IN ('ready','failed','delete_failed')
                      AND updated_at >= now() - interval '24 hours') AS completed_24h,
                   count(*) FILTER (WHERE status IN ('failed','delete_failed')
                      AND updated_at >= now() - interval '24 hours') AS failed_24h
            FROM research_document
        """
    else:
        await store.ensure()
        statement = """
            SELECT count(*) FILTER (WHERE status = 'queued' OR (status = 'running' AND NOT EXISTS (
                       SELECT 1 FROM jsonb_each(steps) AS step WHERE step.value->>'status' = 'running'
                   ))) AS queued,
                   count(*) FILTER (WHERE status = 'running' AND EXISTS (
                       SELECT 1 FROM jsonb_each(steps) AS step WHERE step.value->>'status' = 'running'
                   )) AS running,
                   count(*) FILTER (WHERE status IN ('succeeded','failed')
                      AND updated_at >= now() - interval '24 hours') AS completed_24h,
                   count(*) FILTER (WHERE status = 'failed' AND updated_at >= now() - interval '24 hours') AS failed_24h
            FROM report_run
        """
    async with store.db.connect() as conn:
        data = dict((await conn.execute(text(statement))).mappings().one())
    data["failure_rate_24h"] = data["failed_24h"] / data["completed_24h"] if data["completed_24h"] else None
    return data


@router.get("/status", dependencies=[Depends(guard)])
async def internal_status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    values = {}
    for name, store in (("reports", getattr(request.app.state, "report_store", None)), ("research", getattr(request.app.state, "research", None))):
        try:
            values[name] = await task_counts(store, research=name == "research")
        except SQLAlchemyError:
            values[name] = None
    ledger = request.app.state.model_usage
    try:
        values["model_usage_utc_day"] = await ledger.totals() if ledger else None
        values["daily_limit_micro_usd"] = integer_env("MODEL_DAILY_LIMIT_MICRO_USD")
        values["daily_warning_micro_usd"] = integer_env("MODEL_DAILY_WARN_MICRO_USD")
    except (SQLAlchemyError, ValueError):
        values["model_usage_utc_day"] = None
    values["redis_execution_signals"] = None
    broker = os.getenv("REPORT_BROKER_URL", "")
    if broker.startswith(("redis://", "rediss://")) and getattr(request.app.state, "report_store", None):
        try:
            from redis.asyncio import from_url
            from redis.exceptions import RedisError
        except ImportError:
            return values
        try:
            redis = from_url(broker, socket_connect_timeout=1, socket_timeout=1)
            async with redis, asyncio.timeout(2):
                values["redis_execution_signals"] = await redis.llen("analysis-reports")
        except (RedisError, TimeoutError, ValueError):
            pass
    return values
