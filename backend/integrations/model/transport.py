"""Instrumented HTTP attempt without model input or output logging."""
import asyncio
import json
import os
import re
from urllib.parse import unquote, urlsplit
import time
from uuid import uuid4

import aiohttp
from sqlalchemy.exc import SQLAlchemyError

from integrations.langfuse import export_model
from features.telemetry.repository import UsageLimit, integer_env, provider_usage
from features.telemetry.metrics import MODEL_LATENCY, MODEL_TOKENS, event, opaque_ref, usage_store


from shared.generation import (
    ModelAuthError, ModelBudgetError, ModelError, ModelNotConnected,
    ModelRateLimit, ModelTimeout, ModelUnavailable,
)


def _extract_payload_texts(payload):
    texts = []
    instructions = payload.get("instructions")
    if isinstance(instructions, str):
        texts.append(instructions)
    for item in payload.get("messages", []):
        if isinstance(item, dict) and isinstance(item.get("content"), str):
            texts.append(item["content"])
    raw_input = payload.get("input")
    if isinstance(raw_input, str):
        texts.append(raw_input)
    elif isinstance(raw_input, list):
        for item in raw_input:
            if isinstance(item, str):
                texts.append(item)
            elif isinstance(item, dict):
                content = item.get("content")
                if isinstance(content, str):
                    texts.append(content)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            texts.append(part["text"])
    return texts


def protect_model_context(payload):
    """Block known deployment secrets and private-key blocks before egress."""
    secrets = [os.getenv(name, "") for name in (
        "AI_MODEL_API_KEY", "AI_OWNER_ACCESS_TOKEN", "OBS_METRICS_TOKEN", "WORKSPACE_SESSION_SECRET",
        "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "POSTGRES_PASSWORD", "WORKSPACE_SMTP_PASSWORD",
    )]
    for name in ("DATABASE_URL", "OBS_DATABASE_URL"):
        raw = os.getenv(name, "")
        try:
            if password := urlsplit(raw).password:
                secrets.extend((password, unquote(password)))
        except ValueError:
            continue
    texts = _extract_payload_texts(payload)
    if any(
        any(len(secret) >= 8 and secret in content for secret in secrets)
        or re.search(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", content)
        for content in texts
    ):
        event("model_context_rejected")
        raise ModelError()


async def tracked_attempt(adapter, payload, max_bytes, attempt):
    protect_model_context(payload)
    config = adapter.config
    call = uuid4()
    store = usage_store.get()
    try:
        limit = integer_env("MODEL_DAILY_LIMIT_MICRO_USD")
        warn = integer_env("MODEL_DAILY_WARN_MICRO_USD")
        reserve = integer_env(f"MODEL_{adapter.kind.upper()}_CALL_MAX_MICRO_USD")
    except ValueError:
        raise ModelBudgetError("模型预算配置无效。") from None
    budget_active = bool(limit or warn)
    if budget_active and (not store or not reserve or (limit and warn > limit)):
        raise ModelBudgetError("模型预算需要 PostgreSQL 和明确的单次费用上界。")
    if store:
        try:
            await store.reserve(call, adapter.kind, reserve, limit, warn)
        except UsageLimit as exc:
            event("model_budget_denied", kind=adapter.kind)
            raise ModelBudgetError(str(exc)) from None
        except SQLAlchemyError:
            event("model_usage_unavailable", kind=adapter.kind)
            if budget_active:
                raise ModelBudgetError("模型预算账本暂不可用。") from None
            store = None
    started = time.monotonic()
    started_ns = time.time_ns()
    provider_ref = None
    outcome = "error"
    parsed = None
    status = None
    error_type = None
    try:
        async with adapter.http.post(
            config.url, json=payload, headers=adapter.headers,
            timeout=aiohttp.ClientTimeout(total=config.timeout), allow_redirects=False,
        ) as response:
            status = response.status
            provider_ref = opaque_ref(response.headers.get("x-request-id"))
            body = bytearray()
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise ModelError()
            try:
                parsed = json.loads(body)
            except ValueError:
                if status == 200:
                    raise ModelError() from None
            if status in (401, 403):
                raise ModelAuthError()
            if status == 429:
                raise ModelRateLimit()
            if status in (408, 504):
                raise ModelTimeout()
            if status >= 500:
                raise ModelUnavailable()
            if status != 200 or not isinstance(parsed, dict):
                raise ModelError()
            outcome = "ok"
            return parsed
    except aiohttp.ClientConnectorError:
        error_type = ModelNotConnected.code
        raise ModelNotConnected() from None
    except TimeoutError:
        error_type = ModelTimeout.code
        outcome = "timeout"
        raise
    except aiohttp.ClientError:
        error_type = ModelUnavailable.code
        raise ModelUnavailable() from None
    except asyncio.CancelledError:
        error_type = "cancelled"
        outcome = "cancelled"
        raise
    except ModelError as exc:
        error_type = exc.code
        raise
    finally:
        elapsed = time.monotonic() - started
        usage = provider_usage(adapter.usage_payload(parsed))
        inputs, outputs, total, cost = usage
        MODEL_LATENCY.labels(adapter.kind, outcome).observe(elapsed)
        for direction, count in zip(("input", "output", "total"), (inputs, outputs, total)):
            if count is not None:
                MODEL_TOKENS.labels(adapter.kind, direction).inc(count)
        event("model_request", kind=adapter.kind, provider=config.provider, error_type=error_type,
              model_call_id=str(call), attempt=attempt, status=status,
              outcome=outcome, provider_request_ref=provider_ref, duration_ms=round(elapsed * 1000),
              input_tokens=inputs, output_tokens=outputs, total_tokens=total, provider_cost_micro_usd=cost,
              reserved_micro_usd=reserve)
        if cost is not None and reserve and cost > reserve:
            event("model_cost_above_reservation", kind=adapter.kind, model_call_id=str(call),
                  provider_cost_micro_usd=cost, reserved_micro_usd=reserve)
        if store:
            try:
                await store.settle(call, usage, round(elapsed * 1000), outcome, provider_ref)
            except SQLAlchemyError:
                event("model_usage_settlement_pending", kind=adapter.kind, model_call_id=str(call))
        if outcome != "cancelled":
            await export_model(adapter.http, adapter.kind, outcome, usage, started_ns)
