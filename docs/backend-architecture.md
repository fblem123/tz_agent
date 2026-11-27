# 后端模块与模型接口

`backend/main.py` 组装应用、路由和生命周期。业务代码按功能放在 `backend/features/`，包括持仓、自选、交易、策略、行情分析、工作台、助手和运行监控。

- `api.py` 负责 HTTP 入参、访问依赖和响应。业务规则放在 `service.py` 或该模块的命名业务文件，例如助手的 `knowledge.py` 和持仓的 `valuation.py`。
- `repository.py` 及带业务前缀的 repository 文件负责查询、持久化和锁。需要同时修改持仓和交易的用例由交易服务协调同一个数据库事务。表定义和会话引导仍集中在 `models.py`、`database.py`。
- `integrations/` 负责行情源、SMTP、模型和 Langfuse。业务服务通过具名方法和模型契约调用。跨业务模块使用明确的入口，例如持仓快照 `features.portfolio.repository.snapshot` 和工作台密钥配置 `features.workspace.session.session_key`。
- `shared/` 只存放多个功能模块共用的能力，包括资产标识与锁、模型请求契约、应用错误与 HTTP 读取。各功能的业务计算保留在自己的目录。

## 切换模型接口

持仓意图和 RAG 只调用 `Generator.generate(GenerationRequest)`。请求包含指令、文本、项目定义的结果结构和输出上限，返回经过验证的同一结果类型。适配器负责服务端模型名、授权头、供应商参数、响应解析及使用量统计。当前能力是结构化文本，模型适配器未提供逐 token 流式输出、图片或工具调用。网页的 SSE 仍用于传递进度和完整结果。

| AI_MODEL_PROVIDER | AI_MODEL_URL | 凭据 |
| --- | --- | --- |
| `deepseek_chat` | DeepSeek Chat Completions 完整地址，例如 `https://api.deepseek.com/chat/completions` | API Key |
| `openai_chat` | 兼容严格 JSON Schema 的 Chat Completions 完整 POST 地址 | API Key |
| `ollama` | Ollama 原生 `/api/chat` 完整地址，例如同一网络命名空间中的 `http://127.0.0.1:11434/api/chat` | 回环地址可省略密钥，远端使用 HTTPS 和网关凭据 |

同时设置 `AI_MODEL_NAME` 和必要的 `AI_MODEL_API_KEY`，重启后端生效。旧环境省略 `AI_MODEL_PROVIDER` 时，DeepSeek 官方域名继续自动选择 DeepSeek，其余地址选兼容适配器。启动会校验配置并记录具体缺项。配置无效时，助手页面会在登录后显示原因，账本服务继续提供服务。

模型调用的总超时包含排队、请求和重试等待。仅连接尚未建立或收到 429 时尝试重试。鉴权失败、请求超时、返回无效结构和上游服务错误直接上报。API 区分鉴权、限流、超时、服务异常和无效响应。已有预算、用量和脱敏逻辑覆盖各适配器。

参考 [Ollama Chat API](https://docs.ollama.com/api/chat) 和 [DeepSeek Chat Completions API](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。
