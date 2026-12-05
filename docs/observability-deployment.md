# 可观测性、预算及备份部署

## 发布前检查

- 主机只需开放前端或上游 TLS 网关。Compose API 默认绑定主机 `127.0.0.1:8000`；PostgreSQL 不发布端口。前端 Nginx 拒绝 `/internal/*`。远程采集使用受信内网或 SSH 隧道。外部数据库 同样使用私有网络、TLS 与访问控制。
- 将本阶段示例的变量填入服务器受限的 `.env`（权限 `0600`）或部署平台的密钥管理。禁止把 `.env`、非公开研报、数据库转储、模型密钥和采集认证令牌放入镜像、Git、前端构建或模型输入。避免将 `docker compose config` 展开结果、进程环境及请求头写日志。用 `docker compose config --quiet` 验证。
- `OBS_DATABASE_URL` 指定保存模型用量和全局预算的 PostgreSQL。第一次使用会追加 `model_usage_attempt` 与两个索引。连接账户需具备相应 schema 的创建权限。该迁移没有改写现有业务表。
- `OBS_METRICS_TOKEN` 至少 32 字符。Bearer 认证后用 `/internal/metrics` 采集 API 完成响应头延迟、状态计数、当前进程模型 HTTP 耗时与 token。API 错误率以状态码计数除以总计数。用内网 `/internal/status` 读取 UTC 当日模型用量及预算配置。无数据时区分空计数、未知费用与未配置服务。
- API 返回 `X-Request-ID`，可接受格式正确的 UUID。JSON 事件用它关联请求、业务任务 UUID、服务端账本身份与模型请求 UUID。每次模型尝试记录供应商适配器、错误分类和耗时。供应商响应标识只留哈希引用。SSE 延迟计算到响应头，模型耗时计算到供应商 HTTP 调用结束。部署应限制日志读取和保留时长。流式业务错误通过独立 SSE 计数观测，例如 HTTP 200 后发送的预算错误事件。
- Langfuse 可选，使用 OTLP HTTPS 元数据白名单。只发送随机追踪标识、调用类别、时长、结果状态和出现的 token 字段。原始持仓、问题、提示词、生成内容、文档、业务任务标识、身份和凭据留在业务系统。Langfuse 超时上限为 0.5 秒，对业务成功不设依赖。
- 全局日预算及提示值按 UTC 日配置，单位为百万分之一美元。每次 HTTP 调用先登记保守上界，缺失用量或费用的调用继续占用预留额度。配置确认供应商返回字段为实际 USD 费用后，`MODEL_ACCEPT_PROVIDER_USD_COST=true` 才启用账单字段。token 单独记录，从未用字数、未确认价格或缺失字段冒充实际账单。供应商报出的费用超过设定上界时会记录超额并按实际回填，随后调用按新余额检查。需要精确财务对账时，以供应商结算明细为准。
- PostgreSQL 账本不配置时，模型调用可以依靠结构化日志和当前进程指标。设置了限额或提示但账本不可用时，付费调用会停止。启用 Langfuse 并不启用预算。出站前会拦截已配置的部署密钥及标准私钥块；用户另行输入的秘密需要依靠资料审查和权限控制。

## 备份与隔离恢复

备份包含部署使用的账本及用量数据库。已有的旧版归档仍可通过原有脚本恢复。

1. 暂停账本写入，按同一时点获取备份。将备份保存在权限受限的目录。
2. 用 `pg_dump -Fc -d tzagent` 导出 PostgreSQL。对 SQLite 可用 `python3 scripts/verify_backup.py create /private/backup/run --sqlite /mounted/data/investment.db`。用 `--pg-dump ledger /private/backup/ledger.dump` 将 PostgreSQL 转储加入同一归档，再运行 `verify` 校验。
3. 在隔离 PostgreSQL 的空库中运行 `pg_restore --exit-on-error --no-owner --no-privileges -d restore_target postgres-ledger.dump`。SQLite 使用 `python3 scripts/verify_backup.py restore-files /private/backup/run /private/restore/new-data` 恢复。比较持仓、交易和用量记录，并抽查只读接口。
4. 生产数据恢复需核对备份时间点和覆盖范围。演练使用独立数据库及数据目录。

## 回滚与限制

邮箱重置上线时自动为账号表添加会话版本列，回滚保留该列。如果曾执行密码重置，回滚到不校验该列的版本前应轮换工作台会话签名密钥，并同步网关与后端配置，使已签发会话全部失效。密码哈希仍使用相同算法。

回滚应用版本及 Compose 配置即可恢复原运行方式。关闭可选导出时清空 Langfuse 三项配置。预算账本保留以便审计，回滚无需删表。旧版本无法执行此阶段的预算拦截，若临时需要维持限额，应在供应商设置对应账户限额。修改 API 绑定时需确认已有反向代理的接入方式。

API Prometheus 指标为每个 API 进程的运行期计数，多个副本应分别采集并聚合。历史用量来自 PostgreSQL。未提供美元账单字段的供应商只显示实际返回 token 和未定价预留。API 执行中断或账本写入故障留下的未定价记录，应通过供应商对账核实。

下一阶段可增加既有指标采集器的报警规则、长期报表、按供应商账单对账和自动备份演练。始终使用供应商批准的凭据和经过授权的生产窗口。
