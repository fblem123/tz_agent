# 配置参考

本地 Compose 读取根目录 `.env`，并按 Compose 文件显式传入变量。直接启动可用 Uvicorn 的 `--env-file .env`。生产发布将私有配置文件传给容器。配置文件权限设为 `0600`，修改后重启对应进程。模型未配置时账本仍可启动。切换细节见 [模型适配器](backend-architecture.md#切换模型接口)。

## 数据库、会话与行情

| 变量 | 默认值 | 何时必填及用途 |
| --- | --- | --- |
| `DATABASE_URL` | 直接启动使用 backend/data/investment.db 的 SQLite URL，Compose 固定使用容器 SQLite | 生产必填，使用 postgresql+psycopg://… |
| `WORKSPACE_ISOLATION` | false | 生产发布设 true，需要 PostgreSQL 和建工作台 schema 的权限 |
| `WORKSPACE_SESSION_SECRET` | 空 | 私有工作台必填，由发布脚本生成并复用，网关与 API 必须一致 |
| `WORKSPACE_RESERVED_USERS` | 空 | 可选，逗号分隔的保留账号，由发布脚本从 Caddy 用户文件填入 |
| `AI_OWNER_ACCESS_TOKEN` | 空 | 本地单账本启用助手时必填，32–256 字符，生产使用网站会话 |
| `AI_SESSION_SECURE` | true | 可选，单账本助手 Cookie 的 Secure 标志，本机 HTTP 可设 false |
| `AI_INDUSTRY_MAP_PATH` | 空 | 可选，资产到行业的 JSON 文件，容器需挂载 |
| `VERIFY_SSL` | true | 可选，校验行情客户端的 TLS 证书，由直接启动或生产配置传入 |
| `EASTMONEY_SEARCH_TOKEN` | 空 | 可选，东方财富搜索建议接口参数，由部署环境注入，避免写入源码 |
| `EASTMONEY_CLIST_UT` | 空 | 可选，东方财富选股榜单接口参数，由部署环境注入，避免写入源码 |
| `HTTP_PROXY、HTTPS_PROXY、NO_PROXY` | 系统环境 | 可选，行情 HTTP 客户端读取标准代理配置 |

## 模型

| 变量 | 默认值 | 何时必填及用途 |
| --- | --- | --- |
| `AI_MODEL_PROVIDER` | 空，按地址自动选择 Responses API（`/responses`）、DeepSeek 或兼容 Chat Completions | 可选，推荐显式指定 deepseek_chat、openai_chat、openai_responses 或 ollama，Ollama 必须显式选择 |
| `AI_MODEL_URL` | 空 | 启用模型时必填，完整 POST 地址，允许 HTTPS 或回环 HTTP |
| `AI_MODEL_NAME` | 空 | 启用模型时必填，供应商支持的模型名 |
| `AI_MODEL_API_KEY` | 空 | 启用模型时必填，本机回环 Ollama 例外 |
| `AI_MODEL_REASONING_EFFORT` | 空 | 可选，仅 `openai_responses` 生效，支持 `none`、`minimal`、`low`、`medium`、`high` |
| `AI_MODEL_TIMEOUT` | 10 | 可选，1–30 秒，包含排队、请求和重试等待 |
| `AI_MODEL_RETRIES` | 1 | 可选，0–2 次，仅连接尚未建立或收到 429 时重试 |
| `AI_MODEL_CONCURRENCY` | 2 | 可选，1–16，每进程模型并发数 |

## 邮箱注册（生产环境）

| 变量 | 默认值 | 何时必填及用途 |
| --- | --- | --- |
| `WORKSPACE_SMTP_HOST` | 空 | 启用验证码时必填，SMTP 主机 |
| `WORKSPACE_SMTP_MODE` | starttls | 可选，starttls 或 ssl |
| `WORKSPACE_SMTP_PORT` | STARTTLS 为 587，SSL 为 465 | 可选，按服务商要求覆盖 |
| `WORKSPACE_SMTP_FROM` | 空 | 启用验证码时必填，发件邮箱 |
| `WORKSPACE_SMTP_USERNAME` | 空 | 启用验证码时必填，SMTP 用户名 |
| `WORKSPACE_SMTP_PASSWORD` | 空 | 启用验证码时必填，SMTP 授权码 |

## 日志、预算和 MCP

| 变量 | 默认值 | 何时必填及用途 |
| --- | --- | --- |
| `OBS_DATABASE_URL` | 空 | 持久化模型用量或启用预算时必填，使用 postgresql+psycopg://… |
| `OBS_METRICS_TOKEN` | 空 | 启用内网指标和状态接口时必填，至少 32 字符 |
| `MODEL_DAILY_LIMIT_MICRO_USD` | 0 | 可选，UTC 日金额上限，单位为百万分之一美元 |
| `MODEL_DAILY_WARN_MICRO_USD` | 0 | 可选，UTC 日预警值，单位同上，有上限时不得超过上限 |
| `MODEL_CHAT_CALL_MAX_MICRO_USD` | 0 | 配置日上限或预警时必填且须大于零，每次尝试的保守预留 |
| `MODEL_ACCEPT_PROVIDER_USD_COST` | false | 可选，确认供应商费用字段代表实付美元后启用 |
| `LANGFUSE_HOST` | 空 | 启用 Langfuse 元数据导出时必填，OTLP 服务地址 |
| `LANGFUSE_PUBLIC_KEY` | 空 | 启用 Langfuse 时必填，公钥 |
| `LANGFUSE_SECRET_KEY` | 空 | 启用 Langfuse 时必填，密钥 |
| `TZAGENT_URL` | https://agentzc.online | MCP 客户端可选，自部署时覆盖站点源地址 |
| `TZAGENT_MCP_TOKEN` | 空 | MCP 查询必填，从工作台签发 |

## 发布与测试

| 变量 | 默认值 | 何时必填及用途 |
| --- | --- | --- |
| `TZAGENT_WRITE_PAUSE_FILE` | 空 | 停写发布时设置，指向受限的 Caddy 片段 |
| `TZAGENT_VERIFY_WRITE_PAUSED` | 空 | 发布脚本内部使用，true 时验证候选仍拒绝写入 |
| `TZAGENT_RELEASE` | local | Caddy 模板发布标识，由发布脚本替换 |
| `TZAGENT_API_UPSTREAM` | backend:8000 | Caddy API 上游，由发布脚本替换 |
| `TZAGENT_WEB_UPSTREAM` | frontend:80 | Caddy 前端上游，由发布脚本替换 |
| `PYTHON_BIN` | python3 | 可选，回归使用的 Python |
| `TEST_LOG_DIR` | 临时目录 | 可选，后端回归日志位置 |
| `OBS_TEST_PG` | 无 | 回归脚本生成，隔离 PostgreSQL 的回环端口 |
| `CORE_REGRESSION_DATABASE_URL` | 临时 SQLite | 可选，核心回归切到 PostgreSQL 时只使用空的隔离库 |
| `REG_BROWSER_URL` | http://127.0.0.1:3000 | 可选，浏览器运行器会自动设置隔离地址 |
