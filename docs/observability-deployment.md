# 可观测性、预算及备份部署

## 发布前检查

- 主机只需开放前端或上游 TLS 网关。Compose API 默认绑定主机 `127.0.0.1:8000`；PostgreSQL、Redis 不发布端口。前端 Nginx 拒绝 `/internal/*`。远程采集使用受信内网或 SSH 隧道。外部数据库和 Redis 同样使用私有网络、TLS 与访问控制。
- 将本阶段示例的变量填入服务器受限的 `.env`（权限 `0600`）或部署平台的密钥管理。禁止把 `.env`、非公开研报、数据库转储、模型密钥和采集认证令牌放入镜像、Git、前端构建或模型输入。避免将 `docker compose config` 展开结果、进程环境及请求头写日志。用 `docker compose config --quiet` 验证。
- `OBS_DATABASE_URL` 可用专用 PostgreSQL，或沿用报告、研报数据库。报告及全局预算启用时需要可用账本。第一次使用会追加 `model_usage_attempt` 与两个索引。连接账户需具备相应 schema 的创建权限。该迁移没有改写现有业务表。
- `OBS_METRICS_TOKEN` 至少 32 字符。Bearer 认证后用 `/internal/metrics` 采集 API 完成响应头延迟、状态计数、当前进程模型 HTTP 耗时与 token。API 错误率以状态码计数除以总计数。用内网 `/internal/status` 读取持久化的排队任务数、24 小时内完成和失败数及比例、Redis 待执行信号数和跨 API/worker 的 UTC 当日模型用量。无数据时区分空计数、未知费用与未配置服务。
- API 返回 `X-Request-ID`，可接受格式正确的 UUID。JSON 事件用它关联请求、业务任务 UUID、服务端账本身份与模型请求 UUID。供应商响应标识只留哈希引用。SSE 延迟计算到响应头，模型耗时计算到供应商 HTTP 调用结束。部署应限制日志读取和保留时长。流式业务错误通过独立 SSE 计数观测，例如 HTTP 200 后发送的预算错误事件。
- Langfuse 可选，使用 OTLP HTTPS 元数据白名单。只发送随机追踪标识、调用类别、时长、结果状态和出现的 token 字段。原始持仓、问题、提示词、生成内容、文档、业务任务标识、身份和凭据留在业务系统。Langfuse 超时上限为 0.5 秒，对业务成功不设依赖。
- 全局日预算及提示值按 UTC 日配置，单位为百万分之一美元。每次 HTTP 调用先登记保守上界，缺失用量或费用的调用继续占用预留额度。配置确认供应商返回字段为实际 USD 费用后，`MODEL_ACCEPT_PROVIDER_USD_COST=true` 才启用账单字段。token 单独记录，从未用字数、未确认价格或缺失字段冒充实际账单。供应商报出的费用超过设定上界时会记录超额并按实际回填，随后调用按新余额检查。需要精确财务对账时，以供应商结算明细为准。
- PostgreSQL 账本不配置时，非报告模型调用可以依靠结构化日志和当前进程指标。设置了限额或提示但账本不可用时，付费调用会停止。启用 Langfuse 并不启用预算。出站前会拦截已配置的部署密钥及标准私钥块；用户另行输入的秘密需要依靠资料审查和权限控制。

## 备份与隔离恢复

备份包含持仓 SQLite、配置使用的每个 PostgreSQL 数据库、PDF 原文目录。仍使用 Markdown/TXT 同步时，另外对只读来源目录做同一时点的加密快照。Redis 仅承载可重建的 Celery 执行信号，持久任务由 PostgreSQL 恢复。

1. 申请短暂维护窗口。暂停入口写入并等待在途请求和后台模型结束，然后暂停 API、Celery worker 和 beat。将 PostgreSQL 与持仓数据卷保持在线，按同一停写窗口获取逻辑导出和原文。以下命令是模板，仅在获准的维护环境运行。
2. 对每个 PostgreSQL 数据库用服务器同等或更新版本的 `pg_dump` 生成自定义格式。例如在 Compose 数据库容器执行 `pg_dump -Fc -U research -d research`。先设置 `umask 077` 再重定向到安全磁盘。独立数据库分别生成 dump；同库只导出一次。外部服务使用权限受限的 service 文件或 `.pgpass`，不要将 DSN 密码放进命令行。
3. 在可访问数据库卷的备份主机运行 `python3 scripts/verify_backup.py create /private/backup/run --sqlite /mounted/data/investment.db --pdf-dir /mounted/data/research-pdf --pg-dump research /private/backup/research.dump`。每个独立库追加一个 `--pg-dump 名称 文件路径`，未使用过 PDF 时可省略 PDF 目录。用 `verify` 验证清单、SHA-256 与 SQLite 完整性。备份目录需要加密、访问控制和独立保留策略。
4. 恢复演练使用隔离 PostgreSQL/pgvector、空数据库和新数据目录。执行 `pg_restore --exit-on-error --no-owner --no-privileges -d restore_target postgres-research.dump`。运行 `python3 scripts/verify_backup.py restore-files /private/backup/run /private/restore/new-data`。将新目录作为隔离实例的持仓卷，逐库切换相应连接配置。先检查持仓业务数量、PDF UUID 对应文件、报告及计费记录数量，再抽查向量距离查询、原文哈希和只读接口。
5. 测试完成后仅保留受控的校验记录。生产切换需要单独审批，并明确停写时间、备份时间点和恢复会覆盖的变更。PostgreSQL 及文件副本必须对应同一备份批次，禁止向已有业务库强制覆盖。

## 回滚与限制

回滚应用版本及 Compose 配置即可恢复原运行方式。关闭可选导出时清空 Langfuse 三项配置。预算账本保留以便审计，回滚无需删表。旧版本无法执行此阶段的预算拦截，若临时需要维持限额，应在供应商设置对应账户限额。修改 API 绑定时需确认已有反向代理的接入方式。

API Prometheus 指标为每个 API 进程的运行期计数，多个副本应分别采集并聚合。历史用量来自 PostgreSQL。24 小时研报失败率按仍存在的文档终态计算，已删除文档和旧的重试完成不计入。未提供美元账单字段的供应商只显示实际返回 token 和未定价预留。API 执行中断或账本写入故障留下的未定价记录，应通过供应商对账核实。

下一阶段可增加既有指标采集器的报警规则、长期报表、按供应商账单对账和自动备份演练。始终使用供应商批准的凭据和经过授权的生产窗口。


## 隔离演练结果

通过临时 PostgreSQL/pgvector 和模拟供应商验证了预算预警、额度拦截、账单 token/费用回填、元数据导出及管理接口鉴权。恢复演练重新导入 pgvector 向量和报告夹具，向量余弦距离结果为 0，SQLite 数据与 PDF 内容相符；篡改后的备份被校验拒绝。测试夹具备份约 28 KiB。

测试容器空闲快照的内存约为 API 84 MiB、Nginx 5 MiB、PostgreSQL 81 MiB、Redis 4 MiB。采样时各容器 CPU 均低于 1%；这些数据适用于本次小样本空闲快照。真实供应商费用、真实 Langfuse 接收与生产规模负载还需通过部署验收。
