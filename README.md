# 智仓 Pro · 专业投研与资产工作台

前后端分离的个人股票与公募基金投研管理平台，支持实时行情估值、组合结构归因、前复权蜡烛 K 线与量价诊断、多因子选股与交易台账联动。

## 核心特性

- **持仓总览**：实时计算组合净资产、当日盈亏与累计收益率，内置重仓结构环形图与个股/基金盈亏贡献分布图，支持 UTF-8 / GBK CSV 导入导出。
- **自选观察与深度诊断**：支持纯 6 位代码或拼音简称检索添加沪深北股票、ETF 与场外基金；内置**前复权蜡烛日 K 线 + MA5/10/20 + 成交量联动副图**及多维量化评分诊断抽屉。
- **量化选股**：集成东方财富实时全维因子（PE / PB / ROE / 量比 / 主力净流入）与腾讯核心股票池高可用自动降级，支持大师预设与自定义策略持久化。
- **交易流水**：记录买入、卖出、现金分红台账，支持一键将佣金税费与分红摊薄同步至持仓成本。
- **金融级交互体验**：支持浅色投研工作台与暗黑终端双主题一键切换、等宽金融数字对齐（`tabular-nums`）及 默认每 5 秒静默刷新行情，后台标签页暂停。

## 运维入口

| 任务 | 文档 |
| --- | --- |
| 配置变量、默认值与必填项 | [配置参考](docs/configuration.md) |
| 健康检查、日志、发布及回滚 | [运维手册](docs/operations.md) |
| 备份恢复和模型预算 | [可观测性部署](docs/observability-deployment.md) |
| 核心流程、适配器切换及浏览器回归 | [回归测试](tests/regression/README.md) |

## 本地开发运行

需要 Python 3.11+、Node.js 20 和 npm。Linux/macOS 可以从项目根目录启动后端：

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
.venv/bin/uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log
```

需要启用可选功能时，复制 `.env.example` 为 `.env`，填写配置后给 Uvicorn 加 `--env-file .env`。

### 1. 启动后端（FastAPI · 端口 8000）

```powershell
python -m venv backend/.venv
backend\.venv\Scripts\pip install -r backend/requirements.txt
backend\.venv\Scripts\uvicorn main:app --app-dir backend --reload --reload-dir backend --host 127.0.0.1 --port 8000 --no-access-log
```

### 2. 启动前端（TypeScript + React + Vite + Ant Design + ECharts · 端口 5173）

```powershell
npm --prefix frontend ci
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```

启动后访问：`http://127.0.0.1:5173/`（API 文档位于 `http://127.0.0.1:8000/docs`）。
运行 `npm --prefix frontend run typecheck` 可单独检查类型，`npm --prefix frontend run build` 会先检查类型，再生成生产包。

首页 `/` 由静态 HTML 和内联样式直接渲染。登录或注册时才加载表单组件，进入工作台时加载独立入口 `workspace.html`。发布脚本同时验证两个入口及其静态资源，工作台路由由 Nginx 回退到 `workspace.html`。

## 量化选股算法

量化选股页可在综合评分、估值优先和动量优先之间切换。每日优选自动重新计算，已执行的筛选按原条件重新排序。算法按请求选择，多用户互不影响。

- `GET /api/strategy/algorithms` 返回可用算法和默认值。
- `GET /api/strategy/daily` 和 `GET /api/strategy/screen` 都接受可选查询参数 `algorithm`，例如 `algorithm=value`。省略时使用原有综合评分 `quality`，未知值返回 422。
- 两个结果接口通过 `algorithm` 返回实际算法，标的的 `quality_score` 字段保留原有名称并承载该算法的分数。

## 资产类型与估值

持仓、自选和交易账本使用 `stock`（股票、场内 ETF）或 `fund`（场外基金）。持仓 CSV 中的 `type` 列使用这两个固定值。非法类型会拒绝写入。

持仓页保留暂缺估值的行。只在有有效行情时计算股票市值，基金沿用账本登记金额并要求有效净值。估值不全时，组合显示已估值小计和缺失数量。仓位以可估值金额为分母。升级前的只读审计、迁移与回滚见 [回归与部署说明](tests/regression/README.md#资产类型与缺失估值)。

## Docker 一键部署

```bash
docker compose config --quiet
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/ready
```

部署后访问 `http://localhost:3000`。域名部署的访客可在首页登录或注册，已有会话可直接进入工作台。业务页面仍使用原路径，未登录时会回到首页的登录表单。

启用 PostgreSQL 私有工作台时，新用户通过邮箱、六位验证码和8 至 12 个字符的密码注册。验证码有效期为 10 分钟，60 秒可重发，同一个验证码最多尝试 5 次。注册成功后可用邮箱与密码登录。已有账号可以继续使用原密码。邮箱账号可在登录页点击「忘记密码」，验证注册邮箱后设置 8 至 12 个字符的新密码。重置成功后需要重新登录，旧会话会失效。

生产发布前，将已授权的 SMTP 主机、发件邮箱、用户名、授权码和加密方式填写到传给 `deploy/release.sh` 的私有后端环境文件。字段见 [.env.example](.env.example)。后端支持 STARTTLS 和 SSL，启动后会在 PostgreSQL 增量创建验证码表，已注册账号的工作台归属继续由原 identity 决定。未配置 SMTP 时验证码发送接口返回 503，已有账号仍可登录。回滚时恢复上一发布的网关配置和服务，验证码表可保留。

## AI小助手

复制根目录的 `.env.example` 为 `.env`，填写获授权的 `AI_MODEL_URL`（完整的 Chat Completions POST 地址）、`AI_MODEL_NAME` 和 `AI_MODEL_API_KEY`。通用接口使用 `response_format.type=json_schema`。DeepSeek 官方接口使用 `AI_MODEL_URL=https://api.deepseek.com/chat/completions` 和 `AI_MODEL_NAME=deepseek-v4-pro`，适配器会启用 JSON 模式并关闭思考模式，响应仍由服务端按同一结构校验。DeepSeek 认证使用控制台签发的 API Key。持仓查询的模型请求只发送用户问题和意图定义，持仓明细与计算结果留在应用内。仅配置状态可通过接口查看。适配器选择和模块边界见 [后端架构与模型接口](docs/backend-architecture.md)。Docker Compose 会注入这些变量。本地直接启动后端时，需将变量加载进启动进程的环境。

独立工作台部署使用网站登录会话。单账本开发模式可通过 `AI_OWNER_ACCESS_TOKEN`（32 至 256 个字符）建立一小时的助手会话。HTTPS 部署保持 `AI_SESSION_SECURE=true`，仅本机 HTTP 开发可设为 `false`。

- `GET /api/assistant/status` 返回配置和会话可用性。
- `POST /api/assistant/session` 接收 JSON `{"access_token":"所有者访问令牌"}`，成功后通过 HttpOnly Cookie 建立会话。
- `POST /api/assistant/query` 携带该 Cookie，接收 JSON `{"question":"我当前占比最高的五个持仓是什么？"}`，返回 SSE 事件 `status`、`result`、`done` 或终止事件 `error`。客户端可中止 HTTP 请求来取消等待。错误代码包括 `model_unconfigured`、`model_failed` 和 `request_timeout`。
- 对话页面按工作台保存成功的问答。查询请求可附带 `conversation_id`，历史通过 `GET /api/assistant/conversations` 和 `GET /api/assistant/conversations/{conversation_id}` 读取。每条问题独立识别，历史只用于回看，不随新问题发送给模型。
- 每次请求最多 1,000 字符、调用 1 次只读工具、读取 200 条持仓并展示 20 条结果，端到端查询限时 45 秒。模型超时、重试和进程内并发独立配置。
- 股票按可用行情和股数估值，基金按账本登记金额估值。行情超过 96 小时会标为过旧，基金从净值日结束起计算。此口径未使用交易日历，长假期间也适用。占比以可估值金额为分母。
- 行业汇总读取 `AI_INDUSTRY_MAP_PATH` 指向的 JSON 对象，键格式为 `stock:sh600036` 或 `fund:000001`，值为部署者提供的行业名称。Docker 部署需把映射文件以只读方式挂载到后端容器。缺少映射时归入未分类。基金成分行业敞口暂不支持。

## 资料问答

在「AI小助手」打开「资料库」，导入或粘贴 UTF-8 的 Markdown / 纯文本，每份最多 64,000 字符。保存后选择「资料问答」，答案中的引用可展开查看文件、章节、行号和原文。资料按工作台隔离，资料问答识别同一会话中的追问和本轮条件。Docker 版本使用关键词召回和本地中文向量召回，合并去重、重排，并补充附近的必要原文。每条结论带编号引用，可展开核对服务端提取的原文行。生成时发送本次问题、消歧所需的近期用户问题和至多五个资料片段。资料更新或删除立即影响后续检索，已保存的对话仍保留当时的引用快照。

## 日志、预算及备份

API 返回可关联的 `X-Request-ID`，内部指标使用独立 Bearer 令牌。模型用量保存到 PostgreSQL，费用以供应商实际返回字段为准；未确认费用继续占用其预留额度。Langfuse 可选，只接收元数据。配置见 [.env.observability.example](.env.observability.example)。部署、预算、备份恢复和回滚步骤见 [部署说明](docs/observability-deployment.md)。

## MCP 工具

登录后在「AI小助手」中可签发当前工作台的只读 MCP 令牌。工具包含仓位排行、缺失行情和行业汇总。 [安装与使用](docs/mcp.md)
