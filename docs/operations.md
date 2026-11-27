# 发布、检查与回滚

## 健康检查和日志

在 API 容器或私网直接请求：

| 路径 | 判断依据 |
| --- | --- |
| `GET /health` | HTTP 200 表示进程能响应，无数据库读写。 |
| `GET /ready` | 在 2 秒内确认主账本数据库能执行只读探测时返回 200。数据库失败或超时返回 503。Compose、API 容器健康检查和发布候选检查使用此接口。 |

公网站点保护两个检查接口。未登录得到 403 时，请在私网或容器内探测。就绪检查不触发模型、行情和邮件请求。这些功能应分别用授权测试账号验证，例如执行只读持仓查询、合成资料问答或注册验证码收件。查询测试可省略 `conversation_id`，避免写入历史。

```bash
docker ps --format '{{.Names}} {{.Image}}'
docker exec <api-container> curl -fsS http://127.0.0.1:8000/ready
docker logs --since 15m <api-container>
```

用响应头 `X-Request-ID` 关联 JSON 日志中的 `request_id`。`api_request` 记录路由模板、方法、状态和响应头耗时。`model_request` 记录供应商适配器 `provider`、单次调用耗时、状态、错误类型和已知 token。整个调用超时和无效响应结构分别记录为 `model_deadline`、`model_response_invalid`。SSE 返回 HTTP 200 后仍可能出现业务错误，需检查事件流是否到达 `done`。

日志白名单包含供应商请求标识的哈希和不透明工作台标识。请求体、问题、答案、文档、账本明细、Cookie、Authorization 及密钥均不进入这些事件。请使用请求标识和错误类型排查。指标、预算和备份命令见 [可观测性部署](observability-deployment.md)。

## 发布前

1. 确认工作区干净，目标提交已通过 [回归测试](../tests/regression/README.md)。执行 `docker compose config --quiet`。
2. 先在从备份恢复的隔离库演练数据库变更，并确认候选和上一版是否兼容。涉及约束、数据重写或删除时，保存生产备份、恢复验证记录及逐行映射。工作台资产规范化可参考 [审计与迁移记录](project-review.md#工作台资产唯一键迁移)。
3. 需要停写时先启用网关写门禁，暂停后台写入并排空在途事务。确认写入被拒绝后再备份、审计和迁移。摘要变化或迁移失败时维持停写，确认事务回滚或完成恢复。
4. 从有权限的发布工作区运行：

```bash
WORKSPACE_ISOLATION=true bash deploy/release.sh /private/path/backend.env
```

停写发布传入 `TZAGENT_WRITE_PAUSE_FILE`，候选版通过验证后才恢复写入。发布脚本检查候选就绪、接口和静态资源，通过网关切换前端与 API，再复查公开页面和私有接口。

## 发布后与失败处理

- 在 `/etc/tzagent/releases/<release>/` 查看 `revision`、`image-version`、候选及原网关配置、构建和切换日志。确认 `X-Tzagent-Release` 为目标版本，上一版容器已停止。授权账号应复查登录、持仓、RAG 和模型连通性。切换模型后核对 `model_request.provider` 与配置一致。
- 切换前构建或就绪失败时查候选日志和数据库连通性。切换后验证失败时，发布脚本尝试恢复原网关配置。检查 `rollback.log` 和公网实际发布版本。自动恢复失败时保留相关容器和日志，由运维接管。
- 手动回滚前确认目标应用与当前数据库兼容。按发布记录启动上一版前端和 API，走私网验证 `/ready`。早期版本用 `/health` 加数据库探测。将当前 Caddy 配置的发布标识及上游切到目标版，执行 `caddy validate`、重载及验证，再停止被替换的容器。
- 恢复写入后，如需恢复数据，先在隔离库恢复备份并对比差异，核对备份后新增的交易、持仓和账号。确定合并方案后再实施，避免直接覆盖业务库。


确认目标配置已经写入生产 Caddy 文件后，在网关容器执行：

```bash
docker exec tz_agent-gateway-1 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
docker exec tz_agent-gateway-1 caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
curl -fsSI https://agentzc.online/portfolio-assistant
```
