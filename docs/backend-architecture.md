# 后端模块与模型接口

`backend/main.py` 组装应用、路由和生命周期。业务代码按功能放在 `backend/features/`，包括持仓、自选、交易、策略、行情分析、工作台、助手和运行监控。

- `api.py` 和应用中间件负责 HTTP 入参、工作台身份、响应和错误映射。
- `features/transactions/service.py` 协调买卖、同步、撤销、幂等和事务。交易校验集中在 `rules.py`，`calculation.py` 接收持仓快照及交易，返回重算后的持仓、已实现收益和重放明细。
- `features/portfolio/valuation_service.py` 读取行情与凭证，由 `valuation.py`、`stock_valuation.py` 和 `fund_valuation.py` 计算估值、股票日收益和基金净值期收益。共同的成交现金流与金额舍入放在 `shared/settlement.py`。
- `repository.py` 和交易的 `ledger.py` 负责查询、锁、快照及持久化。交易服务控制同一事务的范围。表定义和迁移入口仍在 `models.py`、`database.py`。
- `integrations/` 承接行情源、SMTP、模型和 Langfuse。持仓页面及助手通过同一估值服务加载数据。
- 后台执行入口负责调度、重试和状态更新，账本写入仍由业务服务负责。当前账本路径由 HTTP 请求执行，行情定时刷新仍由工作台触发。

前端持仓页协调页面状态。桌面表格、手机基金卡片和两类收益依据弹窗作为独立组件，持仓组件共用 `usePortfolioData` 加载管线及金额格式。API 客户端统一解析错误结构并生成交易幂等请求头，页面保留各自的重试和交互状态。

## 切换模型接口

持仓意图和 RAG 只调用 `Generator.generate(GenerationRequest)`。请求包含指令、文本、项目定义的结果结构和输出上限，返回经过验证的同一结果类型。适配器负责服务端模型名、授权头、供应商参数、响应解析及使用量统计。当前能力是结构化文本，模型适配器未提供逐 token 流式输出、图片或工具调用。网页的 SSE 仍用于传递进度和完整结果。

| AI_MODEL_PROVIDER | AI_MODEL_URL | 凭据 |
| --- | --- | --- |
| `deepseek_chat` | DeepSeek Chat Completions 完整地址，例如 `https://api.deepseek.com/chat/completions` | API Key |
| `openai_chat` | 兼容严格 JSON Schema 的 Chat Completions 完整 POST 地址 | API Key |
| `openai_responses` | 兼容 OpenAI Responses API（`/v1/responses`）的完整 POST 地址，支持可选 `AI_MODEL_REASONING_EFFORT` | API Key |
| `ollama` | Ollama 原生 `/api/chat` 完整地址，例如同一网络命名空间中的 `http://127.0.0.1:11434/api/chat` | 回环地址可省略密钥，远端使用 HTTPS 和网关凭据 |

同时设置 `AI_MODEL_NAME` 和必要的 `AI_MODEL_API_KEY`，重启后端生效。省略 `AI_MODEL_PROVIDER` 时，路径以 `/responses` 结尾自动选择 `openai_responses`，DeepSeek 官方域名自动选择 `deepseek_chat`，其余地址选兼容 `openai_chat` 适配器。启动会校验配置并记录具体缺项。配置无效时，助手页面会在登录后显示原因，账本服务继续提供服务。

模型调用的总超时包含排队、请求和重试等待。仅连接尚未建立或收到 429 时尝试重试。鉴权失败、请求超时、返回无效结构和上游服务错误直接上报。API 区分鉴权、限流、超时、服务异常和无效响应。已有预算、用量和脱敏逻辑覆盖各适配器。

参考 [Ollama Chat API](https://docs.ollama.com/api/chat) 和 [DeepSeek Chat Completions API](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)。
