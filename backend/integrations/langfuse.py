"""Optional OTLP JSON export. Only numeric usage and coarse outcome leave this process."""
import os
import time
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp


async def export_model(http, kind, outcome, usage, started_ns):
    host = os.getenv("LANGFUSE_HOST", "").rstrip("/")
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY", "")
    if not all((host, public_key, secret_key)):
        return
    try:
        parsed = urlsplit(host)
        if (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"})
            or parsed.username or parsed.password or not parsed.hostname or parsed.query or parsed.fragment):
            return
        attributes = [{"key": "langfuse.observation.type", "value": {"stringValue": "generation"}},
                      {"key": "tz.model.kind", "value": {"stringValue": kind}}]
        for key, value in zip(("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"), usage):
            if value is not None:
                attributes.append({"key": key, "value": {"intValue": str(value)}})
        payload = {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "tz.model.metadata"}, "spans": [{
            "traceId": uuid4().hex, "spanId": uuid4().hex[:16], "name": f"model.{kind}",
            "kind": 3, "startTimeUnixNano": str(started_ns), "endTimeUnixNano": str(time.time_ns()),
            "attributes": attributes, "status": {"code": 1 if outcome == "ok" else 2},
        }]}]}]}
        async with http.post(host + "/api/public/otel/v1/traces", json=payload,
                             auth=aiohttp.BasicAuth(public_key, secret_key), allow_redirects=False,
                             headers={"x-langfuse-ingestion-version": "4"}, timeout=aiohttp.ClientTimeout(total=0.5)):
            pass
    except (aiohttp.ClientError, TimeoutError, ValueError):
        # Export has no bearing on model success.
        return
