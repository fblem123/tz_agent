"""Configured adapters for Chat Completions and native Ollama chat."""
import asyncio
import json
import logging
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from integrations.model.transport import tracked_attempt
from features.telemetry.metrics import event
from shared.generation import (
    GenerationRequest, ModelCapabilities, ModelError, ModelNotConnected, ModelRateLimit, ModelTimeout, Output,
)

PROVIDERS = {"openai_chat", "deepseek_chat", "ollama"}
logger = logging.getLogger(__name__)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True, repr=False)
class ModelConfig:
    provider: str
    url: str
    name: str
    key: str
    timeout: int
    retries: int
    concurrency: int

    @classmethod
    def load(cls):
        raw_provider, url, name, key = (os.getenv(f"AI_MODEL_{field}", "").strip()
                                        for field in ("PROVIDER", "URL", "NAME", "API_KEY"))
        if not any((raw_provider, url, name, key)):
            return None
        try:
            endpoint = urlsplit(url)
            valid_address = endpoint.hostname and endpoint.port != 0 and not (
                endpoint.username or endpoint.password or endpoint.fragment or endpoint.query
            )
        except ValueError:
            raise ValueError("AI_MODEL_URL 不是有效的模型接口地址。") from None
        provider = raw_provider or ("deepseek_chat" if endpoint.hostname == "api.deepseek.com" else "openai_chat")
        if provider not in PROVIDERS:
            raise ValueError("AI_MODEL_PROVIDER 须为 openai_chat、deepseek_chat 或 ollama。")
        if not name:
            raise ValueError("模型配置缺少 AI_MODEL_NAME。")
        local = endpoint.hostname in LOCAL_HOSTS
        if not valid_address or (endpoint.scheme != "https" and not (endpoint.scheme == "http" and local)):
            raise ValueError("AI_MODEL_URL 须为 HTTPS 地址或本机回环 HTTP 地址。")
        suffix = {"ollama": "/api/chat", "deepseek_chat": "/chat/completions"}.get(provider)
        if suffix and not endpoint.path.endswith(suffix):
            raise ValueError(f"AI_MODEL_URL 须包含 {suffix}。")
        if not endpoint.path.strip("/"):
            raise ValueError("AI_MODEL_URL 须包含完整的 POST 路径。")
        if not key and not (provider == "ollama" and local):
            raise ValueError("模型配置缺少 AI_MODEL_API_KEY。")
        values = []
        for field, default, low, high in (("TIMEOUT", "10", 1, 30), ("RETRIES", "1", 0, 2), ("CONCURRENCY", "2", 1, 16)):
            value = os.getenv(f"AI_MODEL_{field}", default)
            if not value.isascii() or not value.isdecimal() or len(value) > 4 or not low <= int(value) <= high:
                raise ValueError(f"AI_MODEL_{field} 须为 {low} 至 {high} 的整数。")
            values.append(int(value))
        return cls(provider, url, name, key, *values)


class ChatAdapter:
    capabilities = ModelCapabilities()
    kind = "chat"

    def __init__(self, config, http):
        self.config = config
        self.http = http
        self.slots = asyncio.Semaphore(config.concurrency)

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.config.key}"} if self.config.key else {}

    def payload(self, request):
        return {
            "model": self.config.name,
            "messages": [{"role": "system", "content": request.instructions}, {"role": "user", "content": request.text}],
            "max_tokens": request.max_output_tokens,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": request.schema_name, "strict": True, "schema": request.schema.model_json_schema(),
            }},
        }

    def content(self, response):
        choice = response["choices"][0]
        if not isinstance(choice, dict) or choice.get("finish_reason") == "length":
            raise ModelError()
        return choice["message"]["content"]

    def usage_payload(self, response):
        return response

    async def generate(self, request: GenerationRequest[Output]) -> Output:
        payload = self.payload(request)
        try:
            async with asyncio.timeout(self.config.timeout), self.slots:
                for attempt in range(self.config.retries + 1):
                    try:
                        response = await tracked_attempt(self, payload, 65536, attempt + 1)
                    except (ModelRateLimit, ModelNotConnected):
                        if attempt == self.config.retries:
                            raise
                        await asyncio.sleep(0.25 * 2 ** attempt)
                        continue
                    try:
                        return request.schema.model_validate_json(self.content(response))
                    except (ModelError, ValueError, TypeError, IndexError, KeyError):
                        event("model_response_invalid", provider=self.config.provider, error_type=ModelError.code)
                        raise ModelError() from None
        except TimeoutError:
            event("model_deadline", provider=self.config.provider, error_type=ModelTimeout.code)
            raise ModelTimeout() from None
        except (ValueError, TypeError, IndexError, KeyError):
            raise ModelError() from None
        raise ModelError()


class DeepSeekAdapter(ChatAdapter):
    def payload(self, request):
        payload = super().payload(request)
        payload["response_format"] = {"type": "json_object"}
        payload["thinking"] = {"type": "disabled"}
        schema = json.dumps(request.schema.model_json_schema(), ensure_ascii=False, separators=(",", ":"))
        payload["messages"][0]["content"] += "\nReturn one JSON object matching this JSON Schema: " + schema
        return payload


class OllamaAdapter(ChatAdapter):
    def payload(self, request):
        return {
            "model": self.config.name, "stream": False,
            "messages": [{"role": "system", "content": request.instructions}, {"role": "user", "content": request.text}],
            "format": request.schema.model_json_schema(), "options": {"num_predict": request.max_output_tokens},
        }

    def content(self, response):
        if response.get("done") is not True or response.get("done_reason") == "length":
            raise ModelError()
        return response["message"]["content"]

    def usage_payload(self, response):
        if not isinstance(response, dict):
            return None
        incoming, outgoing = response.get("prompt_eval_count"), response.get("eval_count")
        total = incoming + outgoing if type(incoming) is type(outgoing) is int else None
        return {"usage": {"prompt_tokens": incoming, "completion_tokens": outgoing, "total_tokens": total}}


ADAPTERS = {"openai_chat": ChatAdapter, "deepseek_chat": DeepSeekAdapter, "ollama": OllamaAdapter}


def configured_generator(http):
    try:
        config = ModelConfig.load()
    except ValueError as exc:
        logger.warning("模型配置无效：%s", exc)
        return None, str(exc)
    if config is None:
        return None, "未配置模型接口。"
    return ADAPTERS[config.provider](config, http), None
