"""Provider-independent contract for structured text generation."""
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel

Output = TypeVar("Output", bound=BaseModel)


@dataclass(frozen=True)
class GenerationRequest(Generic[Output]):
    instructions: str
    text: str
    schema: type[Output]
    schema_name: str
    max_output_tokens: int


@dataclass(frozen=True)
class ModelCapabilities:
    structured_text: bool = True
    streaming: bool = False
    images: bool = False
    tools: bool = False


class Generator(Protocol):
    capabilities: ModelCapabilities
    async def generate(self, request: GenerationRequest[Output]) -> Output: ...


class ModelError(Exception):
    code = "model_failed"
    message = "模型返回了无效响应，请重试。"


class ModelAuthError(ModelError):
    code = "model_auth"
    message = "模型鉴权失败，请联系管理员检查配置。"


class ModelRateLimit(ModelError):
    code = "model_rate_limited"
    message = "模型请求受到限流，请稍后重试。"


class ModelTimeout(ModelError):
    code = "model_timeout"
    message = "模型请求超时，请稍后重试。"


class ModelUnavailable(ModelError):
    code = "model_unavailable"
    message = "模型服务暂不可用，请稍后重试。"


class ModelNotConnected(ModelUnavailable):
    """Connection failed before the request could be sent."""


class ModelBudgetError(ModelError):
    code = "model_budget"
