"""Low-cardinality metrics and allow-listed correlation events."""
import hashlib
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID, uuid4

from prometheus_client import Counter, Histogram

logger = logging.getLogger("tz.telemetry")
logger.setLevel(logging.INFO)
logger.addHandler(logging.StreamHandler())
logger.propagate = False
request_id = ContextVar("request_id", default=None)
task_id = ContextVar("task_id", default=None)
actor = ContextVar("actor", default=None)
usage_store = ContextVar("usage_store", default=None)
queue_message = ContextVar("queue_message", default=None)

API_LATENCY = Histogram("tz_api_seconds", "API latency in seconds", ["route", "method"])
API_REQUESTS = Counter("tz_api_requests", "API requests by outcome", ["route", "method", "status"])
MODEL_LATENCY = Histogram("tz_model_seconds", "Model HTTP attempt latency", ["kind", "outcome"])
RAG_RETRIEVAL = Histogram("tz_rag_retrieval_seconds", "Knowledge retrieval duration", ["strategy", "outcome"])
RAG_ANSWERS = Counter("tz_rag_answers", "Knowledge question outcomes", ["outcome"])
SSE_EVENTS = Counter("tz_sse_events", "SSE terminal or retry events", ["outcome"])
MODEL_TOKENS = Counter("tz_model_tokens", "Tokens reported by provider", ["kind", "direction"])

FIELDS = {
    "route", "method", "status", "duration_ms", "attempt", "kind", "provider", "outcome", "error_type",
    "model_call_id", "provider_request_ref", "input_tokens", "output_tokens", "total_tokens",
    "provider_cost_micro_usd", "reserved_micro_usd", "step", "queue_message_id",
}


def opaque_ref(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24] if value else None


def mark_owner(request):
    # Current single-account identity is server-issued and contains no personal information.
    actor.set("ledger-owner")
    request.scope["telemetry_actor"] = "ledger-owner"


@contextmanager
def context(*, request=None, task=None, owner=None, queue=None):
    tokens = [(var, var.set(value)) for var, value in
              ((request_id, request), (task_id, task), (actor, owner),
               (queue_message, queue)) if value is not None]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def event(name, **fields):
    context_fields = {"request_id": request_id.get(), "task_id": task_id.get(), "actor": actor.get(),
                      "queue_message_id": queue_message.get()}
    allowed_fields = {key: value for key, value in fields.items() if key in FIELDS}
    logger.info("%s", json.dumps({"event": name, **context_fields, **allowed_fields}, ensure_ascii=False))


class RequestTelemetry:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        supplied = dict(scope["headers"]).get(b"x-request-id", b"")
        try:
            identifier = str(UUID(supplied.decode("ascii"))) if len(supplied) == 36 else str(uuid4())
        except (UnicodeError, ValueError):
            identifier = str(uuid4())
        started = time.monotonic()
        status = 500
        measure = scope["path"].startswith("/api/") or scope["path"] == "/mcp/portfolio"
        recorded = False
        response_started = False
        response_finished = False
        request_token = request_id.set(identifier)
        actor_token = actor.set(None)
        state = scope.get("app")
        store_token = usage_store.set(getattr(getattr(state, "state", None), "model_usage", None))

        def record():
            nonlocal recorded
            if not measure or recorded:
                return
            recorded = True
            route = getattr(scope.get("route"), "path", "unmatched")
            method = scope["method"]
            method = method if method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "OTHER"
            elapsed = time.monotonic() - started
            API_LATENCY.labels(route, method).observe(elapsed)
            API_REQUESTS.labels(route, method, str(status)).inc()
            with context(owner=scope.get("telemetry_actor")):
                event("api_request", route=route, method=method, status=status, duration_ms=round(elapsed * 1000))

        async def traced_send(message):
            nonlocal status, response_started, response_finished
            if message["type"] == "http.response.start":
                status = message["status"]
                response_started = True
                message = {**message, "headers": [*message["headers"], (b"x-request-id", identifier.encode())]}
                # Measure up to headers so a long-running SSE stream does not inflate API latency.
                record()
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                response_finished = True
            await send(message)

        try:
            await self.app(scope, receive, traced_send)
        except Exception as exc:
            event("api_unhandled", error_type=type(exc).__name__)
            started_before_error = response_started
            if not started_before_error:
                await traced_send({"type": "http.response.start", "status": 500,
                                   "headers": [(b"content-type", b"application/json")]})
            body = b'{"detail":"Internal server error"}' if not started_before_error else b""
            if not response_finished:
                await send({"type": "http.response.body", "body": body})
        finally:
            record()
            usage_store.reset(store_token)
            actor.reset(actor_token)
            request_id.reset(request_token)
