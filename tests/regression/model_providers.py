"""Protocol adapters, safe retries and user-visible provider error classification."""
import asyncio
import io
import json
import logging
import os
from collections import Counter
from unittest.mock import patch

import aiohttp
from aiohttp import web
from pydantic import BaseModel

from features.telemetry.metrics import logger
from integrations.model.providers import ModelConfig, configured_generator
from shared.generation import (
    GenerationRequest, ModelAuthError, ModelError, ModelRateLimit, ModelTimeout, ModelUnavailable,
)


class Output(BaseModel):
    value: int


async def main():
    attempts = Counter()

    async def receive(request):
        payload = await request.json()
        if request.path == "/v1/responses":
            key = payload["input"]
            attempts[key] += 1
            assert request.headers["Authorization"] == "Bearer fixture-token"
            assert payload["store"] is False
            assert payload["max_output_tokens"] == 32
            fmt = payload["text"]["format"]
            assert fmt["type"] == "json_schema" and fmt["name"] == "sample" and fmt["strict"] is True
            assert fmt["schema"]["additionalProperties"] is False
            assert fmt["schema"]["required"] == ["value"]
            if key == "responses_reasoning":
                assert payload["instructions"] == "strict json"
                assert payload["reasoning"] == {"effort": "low"}
                return web.json_response({
                    "id": "resp_1",
                    "status": "completed",
                    "output": [
                        {"type": "reasoning", "summary": []},
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": '{"value":11}'}],
                        },
                    ],
                    "usage": {"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
                })
            if key == "responses_incomplete":
                return web.json_response({
                    "id": "resp_2",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [
                        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": '{"value":'}]},
                    ],
                })
            if key == "responses_refusal":
                return web.json_response({
                    "id": "resp_3",
                    "status": "completed",
                    "output": [
                        {"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "nope"}]},
                    ],
                })
            if key == "responses_failed":
                return web.json_response({"id": "resp_4", "status": "failed", "error": {"message": "boom"}})
            assert "instructions" not in payload
            assert "reasoning" not in payload
            return web.json_response({
                "id": "resp_0",
                "status": "completed",
                "output": [
                    {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": '{"value":9}'}]},
                ],
                "usage": {"input_tokens": 8, "output_tokens": 4, "total_tokens": 12},
            })
        key = payload["messages"][1]["content"]
        attempts[key] += 1
        if request.path == "/api/chat":
            assert "Authorization" not in request.headers
            assert payload["format"] == Output.model_json_schema() and payload["stream"] is False
            assert payload["options"] == {"num_predict": 32}
            return web.json_response({"done": True, "message": {"content": '{"value":7}'},
                                      "prompt_eval_count": 6, "eval_count": 3})
        assert request.headers["Authorization"] == "Bearer fixture-token"
        if key == "rate_then_success" and attempts[key] == 1:
            return web.json_response({}, status=429)
        if key == "slow":
            await asyncio.sleep(2)
        if key.isdecimal():
            return web.json_response({}, status=int(key))
        return web.json_response({"choices": [{"message": {"content": '{"value":8}'}}]})

    app = web.Application()
    app.router.add_post("/{tail:.*}", receive)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        async with aiohttp.ClientSession() as session:
            with patch.dict(os.environ, {
                "AI_MODEL_PROVIDER": "ollama", "AI_MODEL_URL": base + "/api/chat",
                "AI_MODEL_NAME": "local-model", "AI_MODEL_API_KEY": "",
            }):
                local, error = configured_generator(session)
                assert error is None and local.capabilities.structured_text and not local.capabilities.streaming
                assert (await local.generate(GenerationRequest("instructions", "local", Output, "sample", 32))).value == 7
            with patch.dict(os.environ, {
                "AI_MODEL_PROVIDER": "openai_chat", "AI_MODEL_URL": base + "/configured-post",
                "AI_MODEL_NAME": "compatible", "AI_MODEL_API_KEY": "fixture-token",
                "AI_MODEL_TIMEOUT": "1", "AI_MODEL_RETRIES": "1",
            }):
                adapter, error = configured_generator(session)
                assert error is None
                assert (await adapter.generate(GenerationRequest("", "rate_then_success", Output, "sample", 32))).value == 8
                assert attempts["rate_then_success"] == 2
                for question, expected, count in (
                    ("401", ModelAuthError, 1), ("403", ModelAuthError, 1), ("429", ModelRateLimit, 2),
                    ("503", ModelUnavailable, 1), ("504", ModelTimeout, 1), ("slow", ModelTimeout, 1),
                ):
                    try:
                        await adapter.generate(GenerationRequest("", question, Output, "sample", 32))
                    except expected:
                        assert attempts[question] == count
                    else:
                        raise AssertionError(f"Provider error was not classified for {question}")
            with patch.dict(os.environ, {"AI_MODEL_PROVIDER": "bad", "AI_MODEL_URL": base + "/anything",
                                         "AI_MODEL_NAME": "model", "AI_MODEL_API_KEY": "fixture-token"}):
                adapter, reason = configured_generator(session)
                assert adapter is None and "AI_MODEL_PROVIDER" in reason and "fixture-token" not in reason
            with patch.dict(os.environ, {"AI_MODEL_PROVIDER": "", "AI_MODEL_URL": "https://api.deepseek.com/chat/completions",
                                         "AI_MODEL_NAME": "deepseek-v4-pro", "AI_MODEL_API_KEY": "fixture-token"}):
                assert ModelConfig.load().provider == "deepseek_chat"
            with patch.dict(os.environ, {
                "AI_MODEL_PROVIDER": "", "AI_MODEL_URL": base + "/v1/responses",
                "AI_MODEL_NAME": "gpt-5-mini", "AI_MODEL_API_KEY": "fixture-token",
                "AI_MODEL_REASONING_EFFORT": "",
            }):
                responses_auto, error = configured_generator(session)
                assert error is None and responses_auto.config.provider == "openai_responses"
                assert (await responses_auto.generate(GenerationRequest("", "responses_plain", Output, "sample", 32))).value == 9
                for bad_key in ("responses_incomplete", "responses_refusal", "responses_failed"):
                    try:
                        await responses_auto.generate(GenerationRequest("", bad_key, Output, "sample", 32))
                    except ModelError:
                        pass
                    else:
                        raise AssertionError(f"Expected ModelError for {bad_key}")
                # Verify secret-egress protection covers Responses API string input and instructions
                for secret_req in (
                    GenerationRequest("", "leak fixture-token here", Output, "sample", 32),
                    GenerationRequest("leak fixture-token here", "safe", Output, "sample", 32),
                ):
                    try:
                        await responses_auto.generate(secret_req)
                    except ModelError:
                        pass
                    else:
                        raise AssertionError("Responses API failed to block secret egress")
            with patch.dict(os.environ, {
                "AI_MODEL_PROVIDER": "openai_responses", "AI_MODEL_URL": base + "/v1/responses",
                "AI_MODEL_NAME": "gpt-5-mini", "AI_MODEL_API_KEY": "fixture-token",
                "AI_MODEL_REASONING_EFFORT": "low",
            }):
                responses_explicit, error = configured_generator(session)
                assert error is None and responses_explicit.config.reasoning_effort == "low"
                assert (await responses_explicit.generate(
                    GenerationRequest("strict json", "responses_reasoning", Output, "sample", 32)
                )).value == 11
            with patch.dict(os.environ, {
                "AI_MODEL_PROVIDER": "openai_responses", "AI_MODEL_URL": base + "/v1/chat/completions",
                "AI_MODEL_NAME": "gpt-5-mini", "AI_MODEL_API_KEY": "fixture-token",
            }):
                adapter, reason = configured_generator(session)
                assert adapter is None and "/responses" in reason
            with patch.dict(os.environ, {
                "AI_MODEL_PROVIDER": "openai_responses", "AI_MODEL_URL": base + "/v1/responses",
                "AI_MODEL_NAME": "gpt-5-mini", "AI_MODEL_API_KEY": "fixture-token",
                "AI_MODEL_REASONING_EFFORT": "turbo",
            }):
                adapter, reason = configured_generator(session)
                assert adapter is None and "AI_MODEL_REASONING_EFFORT" in reason
    finally:
        await runner.cleanup()


log = io.StringIO()
handler = logging.StreamHandler(log)
logger.addHandler(handler)
try:
    asyncio.run(main())
finally:
    logger.removeHandler(handler)
events = [json.loads(line) for line in log.getvalue().splitlines()]
assert any(row["event"] == "model_request" and row["provider"] == "ollama" for row in events)
assert any(
    row["event"] == "model_request"
    and row["provider"] == "openai_responses"
    and row["input_tokens"] == 12
    and row["output_tokens"] == 5
    and row["total_tokens"] == 17
    for row in events
)
assert any(row["event"] == "model_context_rejected" for row in events)
assert any(row["provider"] == "openai_chat" and row["error_type"] == "model_auth" for row in events)
assert any(row["provider"] == "openai_chat" and row["error_type"] == "model_rate_limited" for row in events)
assert any(row["provider"] == "openai_chat" and row["error_type"] == "model_timeout" for row in events)
assert "fixture-token" not in log.getvalue() and "rate_then_success" not in log.getvalue()
print("PASS provider selection, Responses API, native Ollama payload, error classification and bounded retries")
